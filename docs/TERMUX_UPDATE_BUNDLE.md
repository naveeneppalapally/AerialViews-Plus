# Termux monitor and curation updates

## Public distribution and its limits

A push to `codex/termux-update-bundle` or a manual **Build Termux Update Bundle**
run is a **rehearsal only**. It builds a seven-day Actions artifact and a
second, read-only job downloads the exact artifact ID, rechecks the pinned
inner ZIP and tries publication twice against a disposable local bare Git
repository. This never updates a public channel. The bootstrap and publisher
are reviewed separately and are not installed from the archive.

Only after these changes are reviewed and merged into protected `main` can the
following channel be created. For an owner-initiated, non-forced push, the
existing **CI / Format, Catalog & Unit Tests** job must pass. CI calls the
read-only builder from that same commit, including its isolated activation
and local publication rehearsal. A fresh job in that same CI run can then
write only the verified bundle using a short-lived GitHub Actions credential.
It never executes files from the artifact, uses no persistent checkout
credential, and sends no token to the phone. Forks, PR runs, manual dispatch,
collaborator/bot pushes and non-owner reruns do not publish. The actor gate
assumes the owner reviews changes before merging; GitHub branch protection
by itself does not imply a human approval.

The intended public endpoint (not live until the first successful publication) is:

```text
https://raw.githubusercontent.com/naveeneppalapally/AerialViews-Plus/termux-bundles/latest.json
```

The ASCII JSON index is at most 1 KiB and has exactly five fields:

- `schema_version`: integer 1
- `source_commit`: exact tested main Git SHA (40 lowercase hex digits)
- `sha256`: inner ZIP digest (64 lowercase hex digits)
- `size_bytes`: positive integer, at most 16 MiB
- `path`: exactly `bundles/<sha256>.zip`, relative to that fixed HTTPS directory

The publisher compares the artifact against a digest recorded **before**
smoke testing, the exact checkout, allowed paths, per-file hashes and catalog.
It checks that source is still the main tip, refuses regressions and different
bytes for the same commit, and rechecks main and the channel just before a
single non-forced push. The content-only branch begins with an orphan commit.
Each update fast-forwards that branch with the ZIP and index in one tree.
If a channel push races another, Git rejects a divergent update. Main and the
channel are separate refs, not one cross-branch transaction.

Each eligible push is tested. When only the source SHA changes and all payload
files and metadata are unchanged, the prior tested index stays in place.
The current tree keeps the newest and preceding ZIP for clients with a cached
index; a client missing one should refresh the index and otherwise keep its
working copy. Older blobs remain in Git history. Publication stops at 32
distinct versions (at most 512 MiB of ZIP payloads) pending owner review of
storage/rollover. Do not force-push to prune history. Protect `termux-bundles`
against deletion, force pushes and unauthorized writes before relying on it.

**This is distribution, not automatic trust or activation.** Anyone can read
the index and ZIP without signing in. A checksum from the same public branch
detects corruption, not malicious replacement or replay. Before unattended
activation a separate trusted consumer still needs an independent binding to
the reviewed commit and digest (or a verified signature/attestation), rollback
protection and a last-known-good fallback. For now use the independently
approved inner SHA-256 and commit described below. No phone job, live catalog,
GitHub Release, signing key or APK publication is changed here.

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
on a copied channel registry. This does not test live YouTube or your particular
Termux installation. The daily curator needs a writable `--registry` copy and
`--out` directory outside the installed slot, even for `--plan-only`. An
import failure can disable shared blocklist/AI filtering, so a working `--help`
command alone does not establish readiness for live curation.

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
the previous receipt. Rollback rechecks the saved ZIP and installed files and
reruns the offline probe. A failed candidate does not change the pointer.
There is no automatic garbage collection or protection against another process
running as the same owner that can rewrite this private store.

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
runtime. The daily local CPU audit uses NumPy, Pillow, and ffmpeg, with optional
Tesseract and language data for OCR. The exact Linux test versions are recorded
in `scripts/requirements-curation-ci.lock`; do not assume those Linux wheels
are installable on Android. Optional CLIP checks need PyTorch and OpenCLIP plus
model weights, and the separate Method 3 path can use local chapter and CLIP
cache files. Those optional inputs and native/platform-specific dependencies are
not bundled or validated on Termux. This bundle does not enable curation to run
on the phone automatically or approve any catalog change.
