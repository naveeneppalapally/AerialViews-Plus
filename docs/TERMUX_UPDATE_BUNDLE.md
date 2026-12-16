# Termux update bundle and isolated activation trial

On the review branch, pushing runs **Build Termux Update Bundle**. Once the
workflow is on the default branch, it can also be dispatched manually from
`main`. It produces a GitHub Actions artifact, not a release asset or APK.
The artifact expires after seven days. The workflow does not schedule or contact
a phone, send alerts, open a proposal, modify the catalog, or deploy anything.
Artifact download is through authenticated GitHub access; this producer does
not add a phone delivery endpoint or put a GitHub token on the phone.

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
curator command-line imports and a zero-network planning run on a copied channel registry. This does not test live YouTube or your particular
Termux installation.

## Isolated local activation test (not an automatic updater)

This is a **separate trusted bootstrap**, not code to launch from the ZIP.
Keep the reviewed `scripts/activate_termux_bundle.py`,
`scripts/build_termux_bundle.py` and `scripts/validate_catalog.py` together
outside the version store. It uses Python 3.10+ on Unix and Java 21+, with no
Git, network download, package installation, token, scheduler or live monitor
state required. Use a dedicated directory under private storage, not shared
Android storage, and a trusted system Python, Java and PATH.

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
the phone. Actions downloads require authenticated access and expire; unattended
delivery still needs an approved source and a trusted way to bind a commit to
its ZIP digest. Do not put a GitHub token in the bundle or use an arbitrary URL.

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
