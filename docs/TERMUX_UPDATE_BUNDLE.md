# Termux monitor and curation updates

## Public distribution and its limits

Pushing `codex/termux-update-bundle` runs **CI** and rehearses publication
in a disposable local Git repository. The rehearsal uses a signed index, but
a different channel label and source ref that production rejects. Running
**Build Termux Update Bundle** manually builds and tests an expiring Actions
artifact; a manual run neither signs an index nor publishes a bundle.

**Production is off by default.** An owner merge alone is not consent to
publish. Normal PR tests, the review-branch rehearsal, and manual build-only
runs do not require publication to be enabled. Eligible `main` pushes can
still build a temporary ZIP with publication off, but cannot sign a
production index or advance the public branch.

Before enabling:

1. Protect `main` and review the tested commit, particularly workflow changes.
   Set up rules targeting **exactly** `termux-bundles` before the first write.
   Block deletion and force pushes, restrict creation and updates to the
   intended publisher, and prevent unrelated workflows or collaborators from
   writing to it. The publisher needs to create an orphan branch once, then
   push directly by fast-forward only. Do not seed it from `main`. Check that
   rules permit that flow without a blanket bypass. A shared Actions token
   is not a per-workflow identity: review other write grants and leave this
   switch off if the required protections cannot be enforced.
2. Only after owner approval, in **Settings → Secrets and variables → Actions
   → Variables**, set the **repository variable** `TERMUX_PUBLICATION_ENABLED`
   to exactly `true` (lowercase, no spaces). Missing, empty, other spellings
   and other values do not opt in. The read-only CI job tests the literal
   value; the production publisher also checks it independently.
3. The switch applies to subsequent eligible pushes, not a one-time release.
   Setting it does not trigger a run. To pause, set it to `false` or remove
   it. Cancel queued or in-progress publication runs and check the channel
   tip separately; changing a variable is not a recall of an existing run.
   Do not rerun an older workflow that predates this gate.

A public update also requires an owner-initiated, non-forced push to protected
`main` in this repository. **CI / Format, Catalog & Unit Tests** must pass.
A separate builder checks the exact same source, packages the monitor and
curation resources, and verifies it offline. A clean signing job receives
only the tested digest and size, and signs only the index using GitHub OIDC
and Sigstore. It has no content-write permission or candidate ZIP. Then a
fresh contents-write job independently verifies the detached proof, exact
ZIP digest and size, source allowlist and catalog. That job never executes
files from the ZIP and has no OIDC signing privilege.

No fork, PR run, collaborator/bot push, manual dispatch or non-owner rerun
can advance the live channel. A review-branch proof cannot pass the main
policy. Branch protection alone is not a human review: the owner is
responsible for reviewing changes before merging. Nothing here changes
an APK, GitHub Release, signing key, live job, or phone installation.

The intended endpoint (not live until the first successful publication) is:

```text
https://raw.githubusercontent.com/naveeneppalapally/AerialViews-Plus/termux-bundles/latest.json
```

The ASCII JSON index is at most 1 KiB. It binds:

- Schema version 2, channel `termux-bundles`, and event `push`.
- Repository ID `1177138810`, owner ID `42688274`, workflow
  `.github/workflows/ci.yml` (ID `343953923`), ref `refs/heads/main`.
- Exact tested source commit (40 lowercase hex digits), exact inner ZIP
  SHA-256 (64 lowercase hex digits) and size (positive and at most 16 MiB).
- CI run ID, run number and attempt; all are positive integers.
- Fixed relative paths `bundles/<sha256>.zip` and
  `bundles/<sha256>.sigstore.json`. Only these paths on the fixed public
  HTTPS endpoint are valid; never use an arbitrary URL. Missing proof,
  unsigned schema 1 and incomplete or mismatched proofs are rejected.

The publisher checks that source is still the main tip, refuses older
source commits and non-increasing run numbers for new versions, and rechecks
main and the channel just before a single non-forced push. The content-only
branch begins with an orphan commit. Each update fast-forwards the ZIP,
proof and index together. Git rejects divergent writes, but main and the
channel are separate refs rather than one cross-branch transaction.

Each eligible push is tested. If only the source SHA changes and the payload
files and metadata are unchanged, the previous signed index stays valid.
The detached proof is independent of the seven-day workflow artifact. The
public tree keeps the newest and preceding ZIP/proof pairs for cached clients.
Older blobs remain in Git history.

### Owner rollover plan at the 32-publication limit

The limit is 32 channel commits (at most 512 MiB of ZIPs plus proofs).
A retry or unchanged payload does not consume another slot. The next changed
payload fails before any push; the existing tip and downloads stay intact.
There is **no automatic rollover**.

1. Disable publication, check for in-flight runs, and independently verify
   and record the last channel commit, source, index hash, signed run number,
   ZIP and proof. Retain the old branch read-only. Never force-push, delete,
   rewrite, or reinitialize it.
2. If continuing, require a separate owner-reviewed migration. Pin a *new*
   protected branch and signed channel identity in the producer and the
   independently installed bootstrap. Require continuity from the recorded
   source, the same workflow identity, and a strictly higher signed run
   number. Keep existing phone receipts, high-water marks and rollback data;
   never reset them to make a migration pass.
3. Rehearse offline with the last old release and the proposed first new
   release, including interrupted migration, stale replay and rollback.
   Only after approval and a successful rehearsal may the owner enable the
   new channel and verify its first release. Keep old clients on the last
   verified release until each trusted bootstrap is deliberately upgraded.

### Trust setup before any unattended installation

The detached proof signs the exact index bytes; matching a checksum from the
same public branch alone is not enough. The verifier uses a trusted GitHub CLI
(`gh`, tested with 2.107.0) and a pinned **Sigstore public-good** root. It
requires one valid timestamp and attestation from GitHub’s OIDC issuer, the
exact workflow and commit, the protected-main source ref and push event, the
repository and owner IDs, the exact run/attempt, and a GitHub-hosted runner.

The reviewed root file is `scripts/trust/termux-sigstore-public-root.jsonl`.
It was obtained independently with the official CLI's TUF-validated
`gh attestation trusted-root --hostname github.com`, selecting the public
root with the public Rekor log, not a file using GitHub's private Sigstore
instance. The checked-in SHA-256 (also pinned in the verifier) is
`3c2cc7f357dc064ec527fdcd78da6e9245c21a381e1abaa0f2b62b186bcac1a1`.
Obtain the initial CLI and roots through a trusted package/bootstrap path.
Keep all trust files and the verifier outside the download/version store.
When signing keys rotate, refresh roots through the official TUF trust path,
review the diff, update the pin together, and rerun offline verification of
existing and new proofs. Never download trust material from the public
update branch or replace it automatically after a verification failure.

### Standalone reader (not a live scheduled job)

The reviewed bootstrap needs `scripts/fetch_termux_bundle.py`,
`termux_bundle_proof.py`, the pinned `trust/` file above, and the three
activation scripts below. Keep that layout together in a **separate** trusted
directory outside the install root. Nothing downloaded can update these files,
the CLI, Java, Python or the trust root. The CLI accepts no alternate channel,
URL, token, repository, or rehearsal switch.

After a production channel exists, obtain the CI **run number** of a known
published production index independently from reviewed release evidence.
Do not use the Actions run ID, the latest unrelated CI run, a rehearsal number,
or a number taken only from the public download. Seed a new private store
once. Never reset a damaged store from an untrusted response.

```sh
root="$HOME/av-verified-updates"
python3 -IB scripts/fetch_termux_bundle.py --root "$root" --minimum-run "$TRUSTED_CI_RUN_NUMBER"
# Subsequent polls, without any credentials:
python3 -IB scripts/fetch_termux_bundle.py --root "$root"
```

Each poll holds the same exclusive lock as manual installation and rollback.
It performs direct HTTPS GETs only, refuses redirects and non-identity encoding,
limits each request to 15 seconds idle and 60 seconds total, requests cache
revalidation and rejects stale warnings or index Age over five minutes. A replay
of an older run is rejected even without HTTP cache headers. An unchanged
valid index cannot prove a newer publication was not withheld.

Before requesting the ZIP, the reader checks the production signature and
atomically records the highest signed run number and exact index hash in
`channel.json`. Older runs and conflicting equal runs cannot install. A retry
of that exact pending index can resume after a failed download, interrupted
process, out-of-space error, incompatible bundle or failed probe. It checks
the exact signed size and SHA-256 **before** parsing the ZIP. Only a successful
offline activation writes `last_applied` together with both receipts in
`active.json`. A deliberate local rollback retains both the high-water mark
and that applied marker. Re-polling the same release will not undo the
rollback; a newer signed release can proceed. Keep both JSON files together.

If the current signed installation is missing or damaged and a normal poll
reports `repair_required`, the owner can explicitly retry with
`python3 -IB scripts/fetch_termux_bundle.py --root "$root" --repair-current`.
Repair is only for the identical signed applied version: the active receipt,
applied marker and signed high-water mark must agree. It cannot undo a manual
rollback or install a new release. A damaged directory is retained under
`versions/.damaged-<sha256>` for owner review, not automatically discarded.
Unknown data or an occupied quarantine may require `storage_review`.

The reader holds at most three installed slots plus one retained damaged
directory. A second quarantine requires owner review. It requires space
for the full unpacking limit, ZIP and 32 MiB reserve, and cleans only
managed scratch and complete revalidated slots not referenced by either
receipt or the incoming index. Never store live state, outputs, or registries
in `versions/` or `.termux-update-work/`. A future job consuming these slots
must coordinate with the same lock for the entire time it uses one.

The command emits JSON. Exit 0 reports `activated`, `already_current`,
`rollback_held` or `repaired`, plus `rollback_available`. Exit 1 reports a
reason. For example, `repair_not_current` refuses repair against a different
or unapplied run; `rollback_invalid` signals damage to a manually rolled-back
version. Other failures include `channel_unavailable` (index
404), `missing_file`, `rate_limited`, `timeout`, `stale_release`, `invalid_proof`,
`low_storage`, `bootstrap_required` or `storage_review`. Do not loop on
failures, downgrade verification, or discard a good installation. A missing
channel is expected before first publication. This standalone command does
not run the daily job, change any schedule, or prove Android CLI compatibility.

## What the ZIP contains

- The approved catalog plus its current manifest, matching generation (JSON and
  gzip) and evidence. The repository catalog validator checks the full snapshot.
- The actual Python monitor, queue, removal-proposal staging, alert and heartbeat
  scripts. It also includes the daily curator, discovery, local audit and
  classification helpers, optional Method 3 sources, catalog tools and channel
  registry/allow/block JSON. Sources and configs are read from the same commit.
- The standalone Java 21+ compiled health harness, shared app extractor core and
  runtime JARs. It uses the pinned [NewPipeExtractor source](https://github.com/TeamNewPipe/NewPipeExtractor/tree/v0.27.1)
  and no Android SDK or Gradle is needed on the phone. The producer workflow's
  commit is the corresponding source for the compiled project modules. The
  bundled version catalog records their Gradle coordinates.
- `bundle-manifest.json` lists schema version, public source commit, catalog
  generation/counts, and SHA-256 and byte size for each file. The archive does
  not include live state, proposals, previews, credentials, APKs, model weights,
  private chapter inputs, or installed OS packages.

## What the workflow verifies

It builds and tests only the two JVM modules, validates the catalog, and
independently verifies and unpacks the ZIP before uploading it. It runs the
monitor using the unpacked JARs against the bundled catalog in simulation, with
no network interface available beyond an isolated namespace. It also runs
offline curation fixture tests against the unpacked scripts and verifies the
curator command-line imports, shared filters and a zero-network planning run
on a copied channel registry. Offline fixtures simulate a timeout, next-day
recovery, rate limiting, and a read-only slot switch and rollback. They do not
test live YouTube or the packages installed on a particular phone.

## Daily curation: private state and retries

`scripts/curation_policy.py` contains the shared channel and AI rules. Planning
and discovery need Python and yt-dlp, not NumPy or Pillow. The CPU audit still
needs its image and media dependencies. A missing or malformed shipped blocklist
or registry stops curation rather than silently disabling filters. The helper
changes the exact ZIP allowlist: a pre-change verifier **rejects** these ZIPs.
Use the matching independently reviewed bootstrap and a separate trial store;
do not mix old and new allowlists or reset a working installation.

From a verified slot, an offline planning check is:

```sh
state="$HOME/av-curation-state"
mkdir -m 700 -p "$state"
python3 -B scripts/daily_curator.py --out "$state" --plan-only --existing-quota 0 --new-quota 0
```

- Use the same private `--out` **outside** the install store across updates
  and rollbacks. An installed bundle requires it; a source checkout retains
  the default `curation_output/local_audit`. Serialize runs against that state.
- `--plan-only` writes `daily_plan.json`, not the live `daily_batch.json`
  readiness reference. Plans carry a run ID, creation time, status and
  candidates. Nonzero quotas can access YouTube. Plans never save registry
  changes, retry state or catalog edits.
- Only consume the matching ready batch and run-scoped audit results; a
  previous pass for the same video ID is not evidence of a new evaluation.
  A `PENDING_FULL_AUDIT` result is not a winner. Keep data awaiting full
  evaluation in private `OUT/pending_full_audit.json` for explicit review
  on a capable machine. This does not set up any automatic transfer.
- On the first real audit, the read-only registry seeds `OUT/registry.json`
  if absent. An existing private `--registry PATH` is still supported. Keep it
  and `--out` together across versions; **do not recopy the seed** on upgrade.
  Current shipped blocks always apply in addition to private ones. Discovery
  learning/promotion requires explicit writable copies via `--blocked` or
  `--trusted`, never the packaged policy. Nothing here edits the approved catalog.
- With valid arguments, exit **0** means complete (or a plan), **2** means
  rate-limited/blocked, **3** means incomplete, and **1** indicates a setup
  or processing failure. Do not loop on failures. A rate limit stops the daily
  run immediately and saves a 24-hour cooldown. `OUT/curation_retry.json`
  holds at most 128 pending candidates; at most three due retries per run count
  against the normal batch budget. Retry after 1, 2, 4, then 7 days (capped),
  including interrupted batches. A full queue pauses fresh discovery rather
  than losing candidates. Ambiguous failures do not penalize a channel or
  permanently mark a video as reviewed. Legacy temporary extraction failures
  can be rediscovered. Explicit private/deleted outcomes only skip discovery;
  they never remove approved videos.

### Conflicting candidate reviews

A definitive rejection for a video blocks new approvals from the same set of
audit files, even if another file contains a pass. File order does not prove
which review is newer. Review the conflict and use a reconciled evidence file
with `--audit-results` after rechecking the video. Existing approved segments
retain their evidence. A live curation run also filters previous winners
against current channel blocks and AI keywords while retaining audit history.

## Isolated local activation test (not an automatic updater)

This is a **separate trusted bootstrap**, not code to launch from the ZIP.
Keep the reviewed `scripts/activate_termux_bundle.py`,
`scripts/build_termux_bundle.py` and `scripts/validate_catalog.py` together
outside the version store. It uses Python 3.10+ on Unix and Java 21+, with no
Git, network download, package installation, token, scheduler or live monitor
state required. Use a dedicated directory under private storage, not shared
Android storage, and a trusted system Python, Java and PATH. The preinstalled
verifier has a fixed allowlist: a new helper or format can require a separately
reviewed bootstrap update, even if the matching new verifier passed CI.

Only approve the exact 40-character commit and 64-character SHA-256 for the
**inner** `termux-update-bundle.zip` from a trusted, reviewed producer run.
Use the checksum in its Actions job summary, not the outer GitHub artifact
digest or a hash taken from an untrusted download. The producer also compares
non-JAR sources to Git. The local bootstrap relies on that approval and verifies
the pinned bytes, declared commit, allowlist, per-file hashes and catalog before
running any candidate code. Simulation is a functional test, **not a sandbox**
for untrusted scripts or JARs. The workflow runs the real activation command
inside its isolated network namespace.

```sh
# Set APPROVED_COMMIT, APPROVED_SHA256 and LOCAL_ZIP from the trusted run first.
root="$HOME/av-update-trial"
python3 -IB scripts/activate_termux_bundle.py --root "$root" install \
  --archive "$LOCAL_ZIP" --source "$APPROVED_COMMIT" --sha256 "$APPROVED_SHA256"

# After activating a second version, restore the preceding approved one:
python3 -IB scripts/activate_termux_bundle.py --root "$root" rollback
```

The updater takes a non-blocking exclusive lock. It stages into a fresh directory,
uses a temporary HOME and state directory, and requires 8/8 simulated checks,
harness integrity and the matching catalog generation. It retains the approved
ZIP and read-only extracted tree in `versions/<sha256>/`. Only then is
`active.json` atomically replaced with both `current` and `previous` receipts;
the command prints the selected directory. Retrying the same version preserves
the previous receipt. Before switching, the updater revalidates the outgoing
installation; if it is invalid, it retains the last verified previous version
when available. If no valid rollback target exists, the updater says so. Rollback
rechecks the saved ZIP and installed files and reruns the offline probe.
A failed candidate does not change the pointer.
The manual tool does not prune installed versions. Neither tool protects
against another process running as the same owner rewriting the private store.

This trial does **not** change any existing scheduled job or deliver updates to
the phone. Unlike the public channel, Actions artifact downloads require authenticated
access and expire. Do not put a GitHub token in the bundle or use an arbitrary URL.

## Manual verification against a Git checkout

Only use a trusted run for an exact reviewed commit. Hashes detect corruption;
they do not make an untrusted branch safe. Run the verifier from a separate
checkout of that commit, not from inside the ZIP, and extract to a new folder:

```sh
python3 scripts/build_termux_bundle.py verify --source COMMIT_SHA \
  --archive termux-update-bundle.zip --extract-to /new/staging/folder
cd /new/staging/folder
python3 -m scripts.monitor.youtube_health_monitor --mode all \
  --daily-sample-size 4 --rolling-batch-size 4 --offline-simulate \
  --state-dir /different/new/state/folder
```

Monitoring requires Termux Python 3.10+ and OpenJDK 21+ (plus `yt-dlp` only for
the optional secondary diagnostic). No change to existing cron, monitor state,
or phone setup is part of this producer. Candidate discovery uses `yt-dlp` and
live YouTube; check whether the platform and yt-dlp build also need a JavaScript
runtime. A full daily visual audit needs NumPy, Pillow, ffmpeg, working
Tesseract with English language data for OCR, and OpenCLIP with PyTorch
and the model weights. Missing checks cannot count as a full pass. The
Linux fixture dependencies in `scripts/requirements-curation-ci.lock` are
not the complete audit environment; do not assume the wheels are installable
on Android. The separate Method 3 path can use local chapter and CLIP cache
files. These inputs and native dependencies are not bundled or validated
on Termux. This bundle does not enable curation to run
on the phone automatically or approve any catalog change.
