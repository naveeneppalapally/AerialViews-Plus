# Existing-library Kaggle review setup, 2026-10-07

The user authorized running the review on Kaggle on 2026-10-07. This supersedes
the earlier no-dispatch instruction for an isolated review job only. Existing
jobs, the live catalog and the installed app remain untouched.

## Credential setup

Use one Gemini project with billing disabled. In the Kaggle notebook editor,
open **Add-ons > Secrets**, add the label **GEMINI_API_KEY**, paste its value in
that secret dialog, and enable access for this notebook. The label can be reused
in other notebooks, but each notebook needs an explicit grant. Kaggle Secrets
are not automatically process environment variables, and a local shell export
does not propagate to Kaggle. Secret definition has no supported CLI command.

The factory already reads `GEMINI_API_KEY` from its process environment or
`UserSecretsClient().get_secret('GEMINI_API_KEY')`. No key belongs in notebook
source, uploaded configs, Git, Android assets, notebook output or chat.

For custom Kaggle cells, this creates the process environment variable without
printing it:

```python
import os
from kaggle_secrets import UserSecretsClient
os.environ['GEMINI_API_KEY'] = UserSecretsClient().get_secret('GEMINI_API_KEY')
```

The AerialViews factory does not need that cell, since it reads the secret itself.
For generic Gemini SDK code, `GOOGLE_API_KEY` takes precedence if both variables
are set. Use one intentional project/key rather than accidentally inheriting a
different project. A key's presence does not verify its validity or billing tier.

Private checkpoint uploading additionally needs **KAGGLE_API_TOKEN**, supplied
through Secrets to that runner. Never embed the locally saved Kaggle token into
uploaded source. The checkpoint Dataset must exist privately before use.

## Isolated readiness notebook

Prepare its source locally:

```sh
python3 scripts/prepare_kaggle_review_preflight.py \
  --output release-review/watermark-review/kaggle-preflight \
  --kernel-slug naveeneppalapally/aerialviews-library-review-readiness
```

The notebook is private and CPU-only. Its initial version checks package availability, whether
FFmpeg starts, and whether the two named secrets are accessible. It prints only
secret availability states, never values or provider exception messages. It
makes zero Gemini requests, decodes no footage, installs nothing and publishes
no catalog. A saved successful run exposes `kaggle-preflight.json` in Kaggle
outputs. Verify/download that output before relying on runtime readiness.

The first saved run completed and its output was downloaded: FFmpeg, jsonschema
and Kaggle were present; yt-dlp was absent and both named secrets were unavailable.
The optional `--yt-dlp-version` and `--wheel-sha256` arguments add one bounded
setup cell for a hash-verified PyPI wheel, with no transitive installations.
The reviewed release is yt-dlp 2026.8.19, wheel SHA-256
`1d57897e94c6665a0a6f9bc54b34e584284e32c034ffab3a7df25d8f7b24eedf`.
PyPI reports Unlicense for this artifact, and the project's official README
distinguishes its Unlicense PyPI wheels from executables with bundled third-party
licenses. This does not establish availability of YouTube streams or full YouTube
JavaScript support in the chosen environment.

Version 2 completed on Kaggle with the reviewed wheel installed. Its downloaded
report confirms FFmpeg, yt-dlp 2026.8.19, jsonschema 4.26.0 and Kaggle 2.0.2.
Both secrets remain unavailable. The report SHA-256 is
`ae41a95e8e142725314de4f5b635e46a5339c2e12b2bf6cb305a05a219103b55`.
Pulled server metadata confirms the notebook is private, CPU-only and
internet-enabled. Original job statuses were rechecked unchanged. The notebook
made zero Gemini requests and inspected no footage.

Open the actual saved notebook at
[AerialViews Library Review Readiness](https://www.kaggle.com/code/naveeneppalapally/aerialviews-library-review-readiness).
The server assigned that canonical slug from the title on first creation; saved
dispatch receipts retain both the originally requested slug and the actual URL.
Use the returned URL/slug for status, output and subsequent notebook operations.

This notebook is not the complete footage review. A successful preflight does
not prove valid credentials, pristine footage, full-timeline coverage or durable
mid-job recovery. Attaching secrets to the final saved execution must be checked
in an isolated rerun; an interactive cell success is insufficient evidence that
a later API-triggered version will retain access.

## Before the full audit

- Fill the actual model/revision and free-project RPM, TPM, RPD, context and
  daily video allowance. Confirm billing remains disabled and account for other
  workloads in the same project. No quota evasion or paid overages.
- Verify the current request contract and clipped-URL/token-probe accounting.
  Until measured, the factory conservatively reserves the complete source
  duration per probe/generation, which can exhaust the daily allowance quickly.
- Run an isolated private checkpoint upload/download checksum round-trip.
  Notebook outputs after completion do not establish termination recovery.
- Add and calibrate dedicated watermark/logo and measured active-picture/aspect
  checks. The current FFmpeg scan checks cuts and black intervals at a smaller
  rendition. Gemini's prompt mentions overlays/framing, but that does not provide
  independent watermark detection or measured TV framing suitability.
- Pilot difficult negatives, clean examples and clean islands beyond hour one.
  Keep evidence and uncertainty explicit before a large 48-source review.

The existing inventory is 48 legacy source windows with approximately 182.018
nominal hours, not 182 independently verified pristine hours. The prepared
all-source config remains at
`release-review/architecture-gap/legacy-review/reaudit-config.json`; its unset
account and recovery fields must not be replaced with guessed values.

The CPU workflow requests no GPU. Before any GPU experiment, recheck the actual
balance and reset time against the 30 hours/week budget. On this turn the Kaggle
account API reported 30 GPU hours remaining with a reset at 2026-10-10 00:00:00;
that snapshot is not an enduring quota guarantee. No existing job was stopped
or restarted by this setup.

## Verification and sources

Local cloud regression suite: 33 tests passed, including secret-value/error
redaction, private CPU notebook preparation, and explicit separation of readiness
from auditing. Live dispatch/result receipts are stored under
`release-review/watermark-review/kaggle-preflight/` and are separate from software
test results. No new footage approvals have been produced by readiness checks.

- [Official Kaggle CLI secrets documentation](https://github.com/Kaggle/kaggle-cli/blob/main/docs/kernels.md#using-secrets-in-kernels)
- [Official Gemini key setup](https://ai.google.dev/gemini-api/docs/api-key)
- [Official Gemini rate limits](https://ai.google.dev/gemini-api/docs/rate-limits)
- [yt-dlp PyPI release and artifact licensing](https://pypi.org/project/yt-dlp/)

## Inspection implementation and controlled pilot

The saved readiness execution now exposes both named Secrets. The user then
provided the project's actual AI Studio table and confirmed the free tier with
billing disabled. Gemini 3.8 Flash has 5 RPM, 250000 input TPM and 20 RPD.
The prepared pilot uses 25 percent headroom, one project ledger, Pacific midnight
reset with daylight-saving handling, and bounded CPU admission waiting. Official
video documentation specifies an 8-hour daily YouTube allowance for free tier.
Until the clipped-URL/countTokens accounting experiment is verified, each video
probe and generation reserves its complete source duration. No savings are claimed.

The new independent `curation/cloud/visual.py` scanner decodes sampled high-detail
frames into memory and retains actual source PTS. It measures encoded dimensions,
pixel aspect ratio, rotation, displayed aspect and black-border leads. OCR checks
one full frame plus four native-detail corner regions. English OCR data is pinned
to upstream commit `87416418657359cb625c412a48b6e1d6d41c29bd`, SHA-256
`7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2`.
Tesseract and this data artifact use Apache-2.0. OCR is a lead generator: missing
text detections do not prove absence of graphical, moving or faint watermarks.
Natural scene text is not automatically rejected as an overlay. No DGC/OpenCLIP
score acts as a watermark-absence or exceptional-quality certificate.

The strengthened Gemini schema requires explicit overlay/framing states and
18 timestamped observations: full frame and four corners in each temporal third,
plus full-frame composition in each third. Incomplete coverage, unknown OCR,
contradictory geometry and unresolved HDR analysis conversion cannot produce a
new full-screen approval. Full-screen eligibility here requires measured native
16:9 composition; footage is never stretched or cropped to remove a watermark.
This is a playlist policy, not an Apple specification or proof of every-frame
absence. Real-footage calibration and false-rejection measurement remain required.

Fresh cloud approvals and ingestion now validate independent visual evidence.
Old cut-only candidates are queued for fresh inspection when resumed. Prompt,
schema, frame hashes, OCR artifact/runtime identities and all visual settings enter
new exact audit identities. Old audits are retained for review, not silently reused.
Signed low-detail and high-detail transport URLs are excluded from durable source
metadata. FFmpeg uses explicit timestamp seek and absolute trimming, preserving
PTS even for a stream starting beyond hour one. Probe/OCR subprocesses are
cancellable; frame count, output size, evidence memory and audit-lead size are bounded.

The isolated notebook is
[AerialViews Watermark Framing Pilot](https://www.kaggle.com/code/naveeneppalapally/aerialviews-watermark-framing-pilot).
It uses CPU only, tests synthetic defects, probes two existing source identities,
and then attempts a small actual factory review if both Secrets are granted.
It does not publish to the app assets, live catalog or installed TV. Its initial
CPU run retrieved one real 4K source's metadata and left the other retrieval
unresolved. A missing system font broke the synthetic watermark fixture; this
was caught before any Gemini request and corrected to Pillow's built-in font.
Source selection is a retrieval pilot, not a creator/footage-family-disjoint
quality benchmark, and its intervals are not approved merely by inclusion.

Prepare a reviewable notebook without dispatching:

```sh
python3 scripts/prepare_kaggle_visual_pilot.py \
  --config release-review/watermark-review/pilot-config.json \
  --kernel-slug naveeneppalapally/aerialviews-watermark-framing-pilot \
  --output release-review/watermark-review/kaggle-visual-pilot
```

The generated notebook never embeds either credential. Enable the existing
Secret labels for this notebook specifically. Save and run once, then verify
`visual-review/cpu-diagnostic.json`, `pilot-status.json`, resolved model revision,
remote receipts, completed audits and each job's operational state. Kaggle's
notebook COMPLETE status alone does not imply successful auditing: the child
runner's return code and structured output must be checked. Do not start another
project auditor concurrently or overwrite an active editor draft.

## Live remote recovery verification

A dedicated private Dataset was created at
`naveeneppalapally/aerialviews-review-checkpoints-20261007`. The unrelated existing
Dataset was not opened or modified. This isolated destination contains metadata
checkpoints only, not video files, decoded frames, API keys or published approvals.
The adapter checks authenticated ownership and current privacy before upload and
again before accepting a receipt. It downloads an exact immutable Dataset version,
checks the hash, detects a changed writer and restores into a new database only.

The real remote test exposed Kaggle's automatic expansion of `.tar` uploads.
Backups now upload with a `.checkpoint` suffix so exact archive bytes survive.
Dataset version 5 passed a real upload/download SHA-256 round trip in approximately
25.36 seconds. A separately downloaded backup was restored, passed SQLite integrity,
retained its measured token cache and recovered its interrupted attempt as attempt
2, preserving the previous ambiguous interruption. These are live remote recovery
results using synthetic state, not footage or Gemini quality results. A termination
inside an actual running Kaggle audit remains a separate verification step.

Before external requests, the factory remotely checkpoints quota reservations.
If a request might have completed before interruption, that reservation remains
charged conservatively. The new runner restores the current remote backup before
using the project ledger. Daily exhaustion stops with resumable state; it does not
rotate keys, projects or models. Dispatch config/model quota freshness is 24 hours.
Reverify stale account/config fields before later batches rather than changing the
verification timestamps without checking them.

## Verification scope and release gates

Local suites after the inspection changes: 51 cloud tests and 34 curation-core
tests passed, including actual local FFmpeg decoding, actual OCR on synthetic
images, no-system-font portability, late introductions, graphical-logo ambiguity,
unknown OCR, aspect/rotation/bars/HDR uncertainty, semantic audit contradictions,
all corners/temporal thirds, cancellation, exact invalidation, private publication
coordination, recovery and Pacific daily resets. Fixtures never enter a production
catalog. Existing Android/catalog files were not changed by this review work.

Still required before claiming the existing library pristine: actual completed
visual/audio audits, independently verified trim boundaries, held-out difficult
footage with exceptional/ordinary/unsuitable/ambiguous labels, creator and footage
family separation, nontext/faint-overlay recall, HDR analysis calibration, footage
reuse reconciliation and rendered TV delivery measurements. Retain legacy labels
until their actual replacement evidence passes publication validation. Do not
report nominal library hours as verified exceptional minutes or invented gains.
Kaggle's current workload terms page was not readable through the documentation
fetch; workload eligibility must remain an explicit production release gate.

Additional primary references:

- [Gemini 3.8 Flash capabilities and context limits](https://ai.google.dev/gemini-api/docs/models/gemini-3.8-flash)
- [Gemini video inputs and free YouTube allowance](https://ai.google.dev/gemini-api/docs/video-understanding)
- [Gemini REST generation and thinking enums](https://ai.google.dev/api/generate-content)
- [FFmpeg timestamp seek behavior](https://ffmpeg.org/ffmpeg.html)
- [Tesseract fast data license](https://github.com/tesseract-ocr/tessdata_fast/blob/main/LICENSE)
- [Kaggle Dataset operations](https://github.com/Kaggle/kaggle-cli/blob/main/docs/datasets.md)
- [Pillow built-in font support](https://pillow.readthedocs.io/en/stable/reference/ImageFont.html#PIL.ImageFont.load_default)

Saved API-created pilot version 3 completed its corrected CPU diagnostic. Actual
Kaggle OCR found the synthetic corner text in about 1.44 seconds, flagged the
synthetic bars, and decoded source PTS 3700000, 3701000, 3702000, 3703000 ms.
One public source's metadata was retrieved in about 2.05 seconds, with measured
3840x2160 availability and actual uploader identity. The other retrieval failed
in about 2.22 seconds and remains unresolved. These are CPU/retrieval measurements,
not exceptional-footage judgments or throughput predictions for long intervals.
Both named Secrets were unavailable in the API-created saved version, despite
being enabled for the preceding UI-saved execution. A successful UI run does not
establish that an API-created version carries its grants. Continue from the
latest notebook through the editor's Secrets grants and Save & Run All; monitor
that execution without another API push. No Gemini request or real footage
approval occurred in version 3. The prepared worker retains the actual audit
stage for the correctly granted saved execution.


## User-saved pilot run and client compatibility correction

The UI-saved run at 2026-10-07 05:36:49 UTC completed as a Kaggle execution,
but the pilot child returned 1. Both GEMINI_API_KEY and KAGGLE_API_TOKEN were
AVAILABLE. Synthetic corner OCR, bars and beyond-hour source timestamps passed.
This is not a completed footage review.

The private checkpoint uploaded as Dataset version 6. It was independently
downloaded, hash-verified and restored locally. The restored ledger contains one
TEXT_CALIBRATION_COUNT_ESTIMATE reservation, no completed calibration and no
footage audit. The runner failed during remote checkpoint verification before
its first Gemini transport call. The reservation stays conservative on recovery.
No Gemini requests were sent in this saved run and no segments were approved.

Root cause: Kaggle's notebook has CLI 2.0.2, while the local environment has 2.2.4.
The older CLI does not implement `datasets status --format json`. Upload succeeds,
then the unsupported status projection exits 2. The adapter now obtains immutable
server versions from the already-authenticated SDK, preserving privacy checks,
plain status readiness polling, byte-for-byte download verification and writer
conflict checks. It does not require upgrading or installing the Kaggle client.
Safe stage-only subprocess failure reporting was added for subsequent failures.

Local verification after this correction: 53 cloud tests and 34 core tests pass.
Regressions cover operation without the CLI format option, writer conflicts and
redacted subprocess errors. The corrected adapter has not yet completed a live
Kaggle audit. Do not claim that the compatibility fix itself has been proven live.

Prepared corrected notebook, not uploaded:
`release-review/watermark-review/kaggle-visual-pilot/corrected-next-version/visual-pilot.ipynb`.
A minimal patch for the exact UI-saved notebook is in
`release-review/watermark-review/kaggle-visual-pilot/notebook-repair.py`.
Insert its lines immediately above `result=subprocess.run(...)` in the final
code cell, then Save Version > Save & Run All in the existing notebook with both
Secrets enabled. The exact bundled adapter replacement and resulting cell were
compiled locally. A complete notebook containing that UI patch is also prepared
as `visual-pilot-ui-repair.ipynb` in the same directory. No additional API push was
made after the user granted Secrets. Existing jobs, catalog and TV are untouched.


## CLI-only dispatch requested by the user

The user explicitly requested applying and running the correction through
Kaggle CLI, superseding the previous monitoring-only promise for this pilot.
The corrected private CPU notebook was pushed with `kaggle kernels push` and
accepted as version 5. Exact notebook ID 137435066 was supplied after confirming
ownership, privacy and that the previous execution had completed. Previous source
was saved locally before dispatch. No browser was opened successfully and no
other notebook was modified.

The version 5 execution completed its synthetic CPU checks. Its structured result
is AWAITING_NOTEBOOK_SECRET_GRANTS: both named Secrets are UNAVAILABLE in this
CLI-created execution. There were zero Gemini requests and zero footage approvals.
The checkpoint Dataset remains version 6. Therefore the new checkpoint adapter
has passed local regression tests but has not yet completed a live round trip
from the corrected notebook. A complete Kaggle execution is not evidence that
the actual audit ran.

Dispatch and output receipts:
`release-review/watermark-review/kaggle-visual-pilot/cli-fixed-run-1791352332/`.
The complete corrected code is already uploaded; no manual code edits are needed.
The installed CLI/SDK has no Secret-grant request field, and Kaggle's official
CLI guide describes Secret setup through the notebook editor with no CLI support.
CLI-only auditing requires an appropriate additional credential provision that
is genuinely available to the runner. Do not work around this by embedding keys
in source, notebook outputs or checkpoint Datasets. No credential workaround
was performed or claimed to work.


## Research-report claim verification

The subsequent supplied investigation report mixes confirmed observations with
inferred platform internals. Confirmed: CLI/API versions 3 and 5 could not access
the Secrets, while the user-saved version 4 could; the current save-kernel request
has no Secret-grant field; official CLI docs provide no command to define Secrets.
The exact backend copying behavior and internal credential-service rejection were
not captured by this runner. Secret exceptions are deliberately redacted, so do
not present a specific `wasSuccessful: false` response as inspected evidence.
Scheduled-run Secret inheritance has not been verified for this account and must
remain a separate bounded experiment, not a guaranteed workaround.

The supplied local command incorrectly put legacy username/key JSON in
KAGGLE_API_TOKEN. Official authentication expects the actual token string there,
or in ~/.kaggle/access_token. Legacy JSON belongs in ~/.kaggle/kaggle.json, with
KAGGLE_USERNAME and KAGGLE_KEY as the alternative legacy environment fields.
Local Kaggle authentication is already configured through the token file; the
pilot currently still requires its named environment Secret for its own access
check. Do not claim that SDK token-file authentication alone bypasses that check.
The supplied scripts/monitor_kaggle.py now exists but targets the older
aerialviews-curator-pilot, not the watermark/framing review. It also prints raw
logs and exception text; it was inspected without execution. Use the explicit
status/output CLI commands for the correct review slug. The suggested
kaggle-visual-pilot/package config path does not exist. Use the actual prepared
pilot-config.json path rather than that nonexistent directory.

Primary sources:
- https://github.com/Kaggle/kaggle-cli/blob/main/docs/kernels.md#using-secrets-in-kernels
- https://github.com/Kaggle/kaggle-cli/blob/main/docs/README.md#authentication


## Headless monitor correction

scripts/monitor_kaggle.py now defaults to the watermark/framing review and
accepts --kernel owner/notebook-slug for other jobs. It authenticates with the
existing local Kaggle configuration and reads status once. It neither dispatches
nor stops jobs. It suppresses SDK diagnostic output and prints only safe
structured status fields, with no raw logs or provider exception bodies.
Three offline regressions pass: review selection without approval claims,
explicit notebook override and redacted operational failures, and unknown
provider-status redaction. A live read-only invocation returned COMPLETE.
The separate saved-version recheck still reported version 5.

Use:

```sh
python3 scripts/monitor_kaggle.py
python3 scripts/monitor_kaggle.py --kernel naveeneppalapally/aerialviews-watermark-framing-pilot
```

Notebook version numbers and checkpoint Dataset version numbers are independent.
The Dataset was already at version 6 before any notebook version 6; a successful
subsequent review may create multiple newer checkpoints. Always inspect
pilot-status.json, audit results and hash-verified receipts before concluding
that auditing or remote recovery completed. Do not infer either from COMPLETE.


## October 10 continuation: old-client recovery and accurate batch states

No newer notebook exists: version 5 still reports unavailable Secrets. No new
kernel was dispatched, stopped or restarted during this continuation. The
existing private checkpoint Dataset was independently verified before an
isolated recovery test. CLI 2.0.2 was taken from its SHA-verified official PyPI
wheel without installing transitive dependencies or changing the global client.
The wheel SHA is 751507e71242bdf5b96f362c3a100270ede71766038b6e5e97605ac7ad141685.
This old CLI does not support the failed --format status option.

The corrected adapter completed a real upload/download round trip with that
old CLI, advancing the dedicated checkpoint Dataset from version 6 to version 7.
It then downloaded the current immutable backup separately and restored a new
SQLite database. All original table row identities, the previous budget
reservation and count cache were preserved. SQLite integrity was ok. Measured
adapter elapsed time was 16.945 seconds, excluding wheel preparation and the
second independent download. This was the old CLI on the local runtime speaking
to Kaggle, not a rerun inside the actual Kaggle container and not a mid-audit
notebook-termination experiment. No Gemini calls, footage approvals, media
files, GPU execution or production publication were involved.

Evidence:
`release-review/watermark-review/cli-20261010-recovery-1791602594/verification.json`
and `release-review/watermark-review/verification-2026-10-10.json`.

The runner now reports all missing credential and expired confirmation gates
together. Missing Secrets are separate from an available-key preflight block.
Quota/API stops, pending failures and runtime/job limits cannot masquerade as a
completed review. Attempt counts are separate from successful job counts, and
new approval counts exclude already-approved intervals after a resume. An exact
job limit with no outstanding work can still finish normally. Retired audit jobs
and unrelated historical CPU fixture jobs do not count as current pending
YouTube review work.

Local execution now reuses the existing saved Kaggle CLI authentication after
verifying the exact account and private checkpoint Dataset. It does not read or
copy the token out of its credential file. The GEMINI_API_KEY still needs to be
available to the CLI auditor from the same user-confirmed free project. Kaggle
containers still require their own Secret grants; local CLI auth is not claimed
to fix those grants. No key is embedded in a notebook, Dataset or config.

Current project-quota confirmation remains dated October 7 and is stale under
the 24-hour runner admission policy. The official model, rate-limit, video and
REST documentation were rechecked October 10, and Dataset privacy was rechecked
through the authenticated account. Only those actually checked timestamps were
refreshed. Project limits and billing confirmation were not silently renewed.
The REST reference now labels VideoMetadata deprecated but still lists its wire
fields. The prepared request retains that documented format; a replacement
processing-options format was not invented from the deprecation notice. Actual
native-media transport/clock checks remain required before approving footage.

Verification: 65 cloud tests and 34 core tests pass, including local saved-auth
reuse, account/privacy rejection, stale-quota gating despite available Secrets,
retryable failures, stopped batches, unchanged existing approvals and exact job
budget completion. The prepared next notebook is under
`release-review/watermark-review/kaggle-visual-pilot/prepared-20261010/`; it was not
uploaded because Secret access and fresh account-limit evidence are unresolved.
The catalog and installed TV app remain unchanged. No claim of pristine quality
or throughput improvement follows from these software/recovery checks.

## October 10 quota renewal and secret-free CPU inspection

After the preceding checks, the user renewed the supplied project limits with
"ok shown you the project quota right, start your work". The configuration now
records that renewal separately from the original October 7 AI Studio table.
The same Default Gemini Project, Gemini 3.8 Flash, 5 RPM, 250000 TPM and 20 RPD
remain configured, with billing disabled and 25 percent admission headroom.
No project or model was switched. Authenticated local readiness now has only
GEMINI_API_KEY_UNAVAILABLE; it does not request the quota table again.

The CLI accepted version 1 of the new isolated notebook
`naveeneppalapally/aerialviews-cpu-library-inspection`. Pulled server metadata
confirmed private visibility, CPU execution, internet enabled, and no GPU/TPU.
The previous visual pilot and other notebooks were not changed or restarted.
Package hashes and dispatch evidence are in
`release-review/watermark-review/kaggle-cpu-library-inspection/20261010/`.

The secret-free stage plans the complete measured source duration, prioritizing
one later-hour window early when available. Its finite two-source trial allows
four windows and 1200 seconds. It uses existing dense FFmpeg cut/black detection
and a 60-second high-detail framing/OCR sample per window, including seconds
30-60 where a late introduction can occur. The unexamined remainder stays
explicit. Possible 180-second islands are inspection leads, never approvals.
Audio, sustained themes, nontext/faint marks, uncertain dissolves and complete
watermark coverage still require further evidence. It makes no Gemini requests,
saves no real MP4s or frames, and cannot publish a production catalog.

Each attempted window is atomically recorded using exact config, source revision
and bounds identity. A compatible completed result is reused on resume; failures
remain retryable. Revision/settings changes invalidate reuse. This stage uses
completed Kaggle outputs, not remote per-window receipts. Abrupt container-loss
recovery remains unproven. After CLI harvest, local SHA receipts can identify
the downloaded evidence without treating it as an audit checkpoint or approval.

For the CLI auditor, an explicit owner-only local key file is now supported:

```bash
python3 -m curation.cloud.review_pilot \
  --config release-review/watermark-review/pilot-config.json \
  --output release-review/watermark-review/local-audit/output \
  --gemini-key-file /absolute/private/path/to/existing-gemini-key
```

The file must belong to the current user, be a regular file with no group/other
access, and contain only the existing project's key. Symlinks, shared files and
invalid content are rejected. The key enters process memory temporarily and
the previous environment is restored even on failure. Its contents never enter
uploaded packages, configs, result files or logs. Kaggle cloud execution still
uses notebook Secrets; this option does not bypass cloud Secret authorization.
Saved local Kaggle CLI authentication is reused after account/privacy checks.

Verification now passes 78 cloud and 34 curation-core tests, 112 total. New tests
cover full-source planning beyond hour one, bad-middle islands, incomplete
visual coverage, exact cache invalidation, per-window interruption recovery,
retryable retrieval/inspection failures, secret-free private packaging, and
private key-file handling. These synthetic tests certify software behavior,
not pristine footage. The active 48-row catalog's JSON SHA, gzip SHA and exact
decompressed bytes remain valid and unchanged. No app was deployed.

Actual version 1 execution completed, but its structured result is
CPU_INSPECTION_INCOMPLETE, not a successful footage review. Both public sources
failed metadata retrieval; zero windows were inspected. Measured worker elapsed
time was 6.179 seconds, excluding notebook environment/setup and queue latency.
The completed outputs were downloaded, and SHA-256 receipts cover all 56 files.
No pristine minutes, approvals or quality improvement were produced.

Version 2 is a separate bounded diagnostic commit to the same isolated CPU
notebook after version 1 completed. It reduces the cap to 300 seconds and one
window and classifies reported metadata failures into safe operational enums.
Provider message bodies, credentials and signed URLs are never stored or shown.
The diagnostic result and its provenance remain separate from version 1 under
the same release-review directory. Access challenges will remain access gates,
not source-quality rejections or a reason to retry across accounts/proxies.

Version 2 completed with CPU_BATCH_DEFERRED. Both sources had available metadata
on this run, so the earlier retrieval failures were not permanent source
rejections. Full-duration plans contain five windows for rI9x6DvOaao and 108 for
EColTNIbOko, including later hours. The first six-minute cut scan timed out at
150 seconds and remained retryable; 112 windows were still unexamined. No visual
sample or complete transition inspection was produced. Total worker time was
155.295 seconds, excluding setup/queue latency. The retained timeout record
cannot distinguish slow decoding from stalled transport because version 2 did
not retain partial decoder progress.

Version 3 is a bounded diagnostic commit after version 2 completed. It retains
partial source-PTS/frame/cut progress on a timeout, explicitly marked incomplete
and ineligible for candidate approval. It records the selected low-resolution
inspection format's codec, dimensions, frame rate and transport protocol, never
its signed URL. Decoder threads are bounded before the FFmpeg input, rather
than relying only on an output thread option. The trial reduces the inspection
window to four minutes, allowing one attempt with a 180-second scan timeout and
480-second overall budget. It is not an automatic unbounded retry loop. The
separate Gemini pilot was prepared again with the renewed quotas and local
key-file option, but was not pushed without access to the Gemini key.

## October 10 existing-notebook CLI access test and fail-fast correction

The user's subsequent instruction stopped further notebook creation and version
pushes. The continuation used the installed Kaggle SDK through the CLI account
to start an interactive CPU session of the original private notebook,
`naveeneppalapally/aerialviews-watermark-framing-pilot` (kernel 137435066).
It saved no new notebook version and requested no GPU. Jupyter kernel creation
returned HTTP 201; an executed probe inside that runtime reported both
GEMINI_API_KEY and KAGGLE_API_TOKEN as UNAVAILABLE. This is a measured failure
of Secret access in this session, not proof that the user's stored keys are
absent, invalid, or removed. The quota confirmation remains accepted.

Only availability enums were returned by the remote probe, never key values.
The test's own Jupyter kernel was shut down and cancellation of its own Kaggle
session (356943952) was accepted. Other jobs were not canceled or restarted.
The original committed execution still reports COMPLETE, which does not mean
its Gemini audit completed. Read-only retrieval attempts for saved versions
4 and 5 returned HTTP errors and did not establish a runnable historical Secret
context. No automatic schedule or historical-version workaround is verified.

An earlier access experiment accidentally displayed part of a temporary session
URL containing a credential. Cancellation of that session (356935500) was
accepted and its local credential cache has been deleted. A subsequent timeout
is not independent proof of token invalidation. Neither the Gemini key nor the
Kaggle API token was displayed. Session URLs and provider exception bodies must
never be emitted by future CLI tooling.

The review runner now checks credentials and quota/docs/checkpoint freshness
before decoding media or running synthetic diagnostics. Missing access returns
an explicit zero-request status without CPU work or remote checkpoint writes.
Once auditing can start, status points to the durable project ledger, so an
interrupted calibration cannot leave a false zero-request claim. The independent
secret-free CPU review stage remains available.

Verification initially found one synthetic corner-text failure under the
bounded OCR timeout. A standalone retry detected the text. Tesseract subprocesses
now use one OpenMP thread, recorded in OCR runtime evidence, without changing
the parent environment. Visual and CPU inspection versions were incremented to
invalidate older cached inspection evidence. These changes passed 81 cloud
tests and 34 curation-core tests, 115 total. These are local software and synthetic
media checks, not proof of real-footage watermark absence or throughput gains.

The full legacy-source review dry run validates 48 targets with zero API requests
or media files. Its inventory is prepared under
`release-review/watermark-review/existing-notebook-cli-recovery-20261010/library-review-plan/`.
Local authenticated readiness has only GEMINI_API_KEY_UNAVAILABLE. Version 3 of
the earlier CPU trial completed with CPU_BATCH_DEFERRED: metadata was available
for both sources, but the attempted four-minute scan failed after 0.154 seconds,
with no measured visual evidence. Its worker elapsed time was 4.245 seconds,
excluding setup and queue time. It did not identify any approved interval.

The active catalog remains generation
`863cae920e0428cf7f396e9b98a3956ef4df84ee639d4ab5899e3b327aff12dd`,
with 48 legacy rows and 182.018 nominal hours. JSON generation/hash, gzip hash
and exact decompressed bytes were rechecked successfully. There are zero new
approvals, zero Gemini requests in these experiments, and no catalog/app
deployment. The 48-source live inspection remains pending runtime Secret access
and successful footage transport. No additional notebook push is planned as a
remedy for Secret access.

## Existing CPU notebook updated through CLI authentication

The user then explicitly requested uploading the prepared code to one of the
three existing notebooks through Kaggle CLI. The update was saved to
`naveeneppalapally/aerialviews-cpu-library-inspection`, retaining kernel ID
137965617 and its original title, as version 4. Private visibility and CPU-only
settings were verified, and normalized source SHA-256 matched the prepared
notebook exactly on readback. No new notebook was created.

The current official CLI documentation describes `kernels push --no-run`.
The installed released CLI 2.2.4 lacks that argument; the inspected official
main implementation at commit 9c57dd74c29904c40ff7879eed33644be89d2e2f sets
`ApiSaveKernelRequest.kernel_execution_type = KernelExecutionType.QUICK_SAVE`.
The upload retained the installed CLI's validation and authentication and
applied that exact request setting through its SDK. It targeted the verified
existing numeric kernel ID and slug, rather than permitting implicit creation.

The server accepted the save, but its status API subsequently reported QUEUED,
RUNNING and COMPLETE. The version-4 output query returned no pilot-status file.
Those execution states do not establish cell execution, Secret availability or
a completed Gemini audit. Save-only behavior must not be claimed empirically
verified solely from this accepted request. No further upload or rerun followed.
The code upload is complete; manual import is no longer required. Secret
authorization and an editor-started Save & Run All remain the next access step.
Evidence is in `existing-cpu-update-receipt.json` under the existing-notebook
CLI recovery directory. No catalog was published or TV app deployed.


## October 10: version 5 Secrets and live Gemini verified

After the user added Secrets and committed the existing CPU notebook, version 5
finished with REVIEW_BATCH_DEFERRED. Both GEMINI_API_KEY and KAGGLE_API_TOKEN
were AVAILABLE and readiness blockers were empty. Synthetic corner-text,
letterbox and source-PTS diagnostics passed. This supersedes the earlier
Secret-access blocker; no additional notebook was created.

The durable ledger records one completed live text calibration with model
revision gemini-3.8-flash, finish STOP, 22 prompt tokens, five output tokens and
27 total tokens. For the Norway source rI9x6DvOaao, the exact first-window
request [0, 600000) ms measured 180819 input tokens. The following generation
returned HTTP_503 after the measured-input admission. There is no valid video
response, proposal or footage audit. Its actual generation usage is unavailable;
the budget reservation remains. The job is RETRYABLE with one attempt, rather
than blacklisted. Two later source windows remain PENDING. The other pilot
source V-oHxEHA0B0 had unresolved metadata retrieval.

Private checkpoint Dataset version 15 was downloaded with its immutable SHA-256,
restored into a new local database and passed SQLite integrity_check. This
verifies remote recovery of the exact measured count, operational attempt,
queue and calibration evidence. A subsequent compatible run can use those
caches and the existing bounded retry policy. The full 48-source review remains
incomplete. There are zero newly approved segments, zero raw media files saved,
no GPU requested and no production publication. The bundled legacy catalog
remains generation 863cae920e0428cf7f396e9b98a3956ef4df84ee639d4ab5899e3b327aff12dd;
JSON/hash, gzip hash and decompressed byte equality pass.

Structured evidence: release-review/watermark-review/
existing-notebook-cli-recovery-20261010/user-secret-run-1791611830/
result-verification.json. The notebook execution state COMPLETE must not be
reported as a successful footage review. No new software change or notebook
push was needed for this verification.


## Authorized CLI resume after Secrets were established

Following the user's request for autonomous CLI operation, one ordinary CLI
push resumed the same existing private CPU notebook as version 6. The server
returned existing kernel ID 137965617 and QUEUED. No new notebook was created,
no GPU was requested and no catalog publication was enabled. The local
preflight confirmed version 5 had completed, review code was unchanged,
quota evidence remained fresh and checkpoint version 15 was private.
An initial local metadata assertion used string booleans against JSON booleans;
it stopped before submission. Correcting the assertion allowed the single
server submission. Receipt: existing-cpu-cli-resume-receipt.json under the
existing-notebook CLI recovery directory.

Version 5 established Secret access for its editor-started execution. Whether
those grants carry into the CLI-started version 6 is an empirical question,
not answered by the CLI documentation's absence of Secret-definition support.
Do not report automatic grant loss or retention without this run's evidence.


Version 6 subsequently completed with AWAITING_NOTEBOOK_SECRET_GRANTS: both
Secrets were UNAVAILABLE, zero Gemini calls and no CPU diagnostics started.
The private Dataset remained version 15. This is direct evidence that this
CLI-started execution did not receive the grants accessible to the editor-run
version 5. It is not evidence about every Kaggle account, scheduled execution,
or internal authorization mechanism. Inspection of the installed CLI and
Kernels SDK found no documented rerun-existing-version command or Secret-grant
request field. No additional speculative pushes followed. Results are in
cli-resume-v6/result-verification.json. Existing authorization covers execution;
the blocking condition is runtime Secret access, not missing user permission.


## Resumable candidate review fixes, October 10

The actual goal remains verified exceptional footage intervals from the existing
library, followed by continued creator/inventory discovery. Successful software
checks or nominal catalog hours are not new approvals.

Three independent execution problems were corrected locally:

- Temporary Gemini 408/500/502/503/504 and transport failures use queue-owned
  backoff, starting at 30 seconds, with at most three total job attempts.
  Retry-After can extend the wait. A durable job_deferrals table preserves the
  not-before time through checkpoint recovery. Cancellation and batch time/job
  budgets remain effective; quota 429 and access failures stop instead of rotating
  keys or models. There are no nested transport retries.
- The scheduler prioritizes AUDIT, INSPECT, PROPOSE, then METADATA. It completes
  already proposed candidates before consuming the remaining daily budget on
  additional proposal work. Refinement stays bounded to one generation per
  parent and requires new independent inspection and audit coverage.
- Explicit existing video URLs are queued without fetching all their metadata
  again before work starts. Availability, actual uploader provenance, duration
  and 4K formats are still verified by source jobs. Collections and searches
  retain their metadata expansion. When measured probe tokens exceed the
  reservation estimate, project admission is raised to that measured count.

Verification: 92 cloud tests and 34 curation-core tests passed, 126 total. New
regressions cover 503 recovery within one run, three-attempt exhaustion,
Retry-After, 429 stopping, cancellation while waiting, recovered backoff,
independent queued work, invalid retry timestamps, candidate-first scheduling,
measured token admission and explicit URL/collection queue behavior. These are
software and synthetic checks, not live footage results.

An offline copy of private checkpoint version 15 passed additive schema
migration with its exact token counts and pending failed job intact. The CPU
queue was constructed for all 48 sources: 47 new metadata jobs, one existing
completed source job, two pending proposal windows and one retryable proposal.
Its measured queue-construction time was 0.220 seconds, not retrieval or audit
latency. This database is a local review artifact, not published evidence.

The existing-notebook package is prepared at:
release-review/watermark-review/existing-notebook-cli-recovery-20261010/
existing-library-resumable-update/visual-pilot.ipynb
It targets the same kernel ID 137965617, covers 48 sources, and caps each batch
at 2400 seconds and 24 job attempts. It has not been uploaded or executed. No
further Secret-less notebook push was made. Its initial diagnostic subset still
contains two sources and does not imply that all 48 have been inspected.

For a CLI-accessible local runner, existing saved Kaggle authentication was
verified, but GEMINI_API_KEY remains unavailable. Supplying the existing Default
Gemini Project key through an owner-only file outside the repository is an
indispensable one-time runtime access step, not a request for execution approval.
Never paste a key into chat, notebook source, configuration or logs. The existing
local key-file option rejects symlinks, shared file modes and invalid content;
its environment scope is removed on exit. The command is:

```sh
python3 -m curation.cloud.review_pilot \
  --config release-review/watermark-review/existing-notebook-cli-recovery-20261010/existing-library-resumable-update/pilot-config.json \
  --output release-review/watermark-review/local-library-review \
  --gemini-key-file "$HOME/.config/aerialviews/gemini-api-key"
```

This runner uses Gemini API calls and CPU diagnostics/stream inspection, never
the local GPU. CPU inspection can still be substantial; cloud-stage separation
must not be claimed complete by provisioning a local key. Before live requests,
recheck current official API documentation and freshness of the confirmed free
project limits. Restored project reservations and exact request caches remain
in force. Outputs stay private; ingestion/publication is a separate release gate.

The legacy app catalog checksum/gzip invariant remains valid and its generation
is unchanged. There are zero new live requests in these implementation checks,
zero newly approved minutes, no GPU dispatch and no app or production deployment.
Evidence: resumable-review-verification.json and cpu-library-queue-verification.json
under the existing-notebook CLI recovery directory.
