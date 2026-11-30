# Playback and curation gap implementation, 2026-10-03

This local release implements the independent software changes from [the gap research](playback-curation-gap-research-2026-10-03.md). It preserves the existing working tree and the bundled 48-source legacy library. It does not turn the library's 182.018 nominal hours into new-contract verified footage. No live audit, Kaggle dispatch, production catalog publication, purchase, or physical-TV upgrade was performed in this implementation.

## Playback contract

A source identifies the video and its revision, creator, provenance, lineage and dimensions. A catalog island has independent bounds, themes, audit status, evidence identity and canonical footage mapping. A playback execution captures a selected portion of that island, its immutable source/canonical bounds, evidence and process owner. Watched spans are separate durable records.

The default eight-minute setting now bounds the selected portion, rather than reserving or playing an entire multi-hour legacy window. Selection subtracts retained history, watched spans and outstanding or uncertain executions. It never joins disconnected gaps. New portions require 180 seconds. When feasible, selection avoids an unusable tail: nine unseen minutes become a six-minute portion with three minutes left. Smaller residuals stay unseen but ineligible. The five explicitly marked short legacy windows are eligible only in legacy review mode.

The existing full-length preference deliberately selects the remaining continuous island; its reservation and interruption quarantine can therefore exceed eight minutes. Choose segment/limit mode for bounded portions. Full mode still obeys catalog bounds and cannot join islands or replay watched intervals.

Room atomically reserves the selected portion. `ARMED` commits before player preparation can produce video or audio. Output progress is captured against the execution, with an ordered, bounded writer independent of the stream-resolution coroutine. Adjacent checkpoints compact into one span. Forward seeks finalize the earlier span and start another at the landing position; the intervening gap is not marked watched. Backward seeks and automatic loops remain disabled for catalog media. Pauses do not consume wall-clock time. Source positions are the clipped local position plus the captured source offset, with an explicit equal-duration canonical mapping.

Normal stop/skip captures progress before stopping the player and commits spans together with execution closure. A one-second source-timeline guard conservatively covers checkpoint/output uncertainty within the selected bounds. It is a development policy, not measured optical proof that every queued output has drained. Renderer/display and audio-tail measurements on the actual TV remain a release gate. A write failure or renderer error with potentially lost output position keeps the selected portion quarantined. Failed preloaded stream URLs are invalidated for the next extraction. Cancellation cannot redirect an old execution's callbacks onto a new one.

On process recovery, demonstrably unarmed reservations close. Armed/playing executions from another process become `UNCERTAIN` and continue blocking their complete selected portions. No age-based expiry, mask rollover or history pruning releases potentially displayed footage. Thus an interrupted default execution quarantines at most its selected eight-minute portion, not its parent multi-hour island.

Catalog refresh, relabeling and theme changes retain history. Same-source intervals remain blocked even if a canonical label changes. Independently established shared canonical identities also block reuploads across sources and themes. Similar landscapes alone are not assigned shared identity.

## Truthful library modes and rendering

Settings now contains **Verified segments only**, default off to preserve existing playback. Off is legacy review compatibility, not a pristine quality claim. On admits only non-short automated approvals with retained evidence. With the current bundled library it explicitly has zero eligible verified segments; there is no unaudited bootstrap inside that mode.

The existing dynamic total-hours/category summary remains. A second summary reports verified hours, hours awaiting review and eligible unseen hours. Category and theme preferences, catalog promotion and history changes update the counts. Operational failure text distinguishes missing verified footage, filtering, reserved/quarantined capacity, unusable short tails and available footage that could not be prepared.

Catalog video uses the saved fit/crop preference. Fit preserves composition with bars where necessary. Crop preserves aspect ratio and can remove edge content to fill the display. Neither mode uses geometric stretch (`RESIZE_MODE_FILL`). Native rendition selection, separately merged audio, Media3 timeline clipping, quality preferences and the prior native-color-path fix remain in place. The user's Vivid preference is preserved. The specific reported problem clip and HDR/SDR appearance still need physical-TV comparison.

Projectivy still receives YouTube delivery. Strict mode excludes unaudited bootstrap and cached fallback replay. External hand-offs conservatively reserve/quarantine bounded catalog selections instead of inventing rendered observations. The launcher has no reliable rendered-span callback in this adapter. Its handling of URI time fragments, loops and cached URLs remains unverified; do not advertise Projectivy as having the app player's authoritative Media3 bounds or proven no-repeat behavior.

## Audit and publication changes

The legacy review command now prepares all 48 sources, not only the 26 explicitly provisional ones. Existing full-source proposal coverage remains resumable beyond hour one. Public YouTube IDs and bounds are stored; raw MP4 files are neither downloaded for storage nor hosted. Dense FFmpeg inspection transiently decodes streaming pixels for cuts and black envelopes. Gemini's native audiovisual audit supplies the quality and sustained-theme judgment. Existing sparse CLIP/DGC scores are not pristine approval certificates.

A failed candidate with completed audits gets at most one refinement generation. Contiguous exceptional subdivisions with the same sustained themes are promising leads, separated by defective subdivisions or theme changes. Each child needs a new dense PTS scan, inward trimming, minimum-duration check and fresh exact audiovisual audits. Parent audit scores or approximate model trims do not approve children. Missing or failed API evidence remains resumable and does not cause content blacklisting. Fixture provenance and the parent canonical source-offset mapping survive refinement. Existing batch job, time, request and project budgets also bound the extra work.

Source-wide legacy windows now retire from the active catalog when approved islands for that source arrive. Their rows and evidence survive in `review_inventory`; other sources remain untouched. This fixes the previous overlapping legacy-window/new-island merge failure and prevents nominal-hours double counting. The active total can legitimately shrink after review. Revocations roll forward. Publication rejects overlapping independently identified canonical footage across sources/themes. Suspected similarity still requires footage-level evidence before assigning canonical identity.

Unscoped legacy video rejections move into a durable review table when a worker resumes. They are not extrapolated to unexamined later footage. A permanent source veto requires an explicit verified entire-source scope and evidence identity. Prior rejection records are preserved.

Publication retains exclusive coordination, immutable generations, JSON/gzip byte equality and checksums. Android retains the sidecar's status, actual source revision/creator metadata, canonical mapping and revocations. Every approved subdivision must have matching candidate identity, pipeline bounds, exact captured request identity/hash, source revision, explicit source clock, completed response/model/usage metadata, stable themes, timestamped evidence and rationale, and no unresolved defects, coverage/audio/provenance uncertainty. Resuming with changed model/settings replans exact new audits, retains old evidence and supersedes stale queued work. Incompatible policy/prompt/schema evidence cannot approve a segment. FPS `1` and `1.0` may compare numerically in parsed JSON; the preserved exact request bytes/hash still distinguish request identities and settings.

FFmpeg point cuts and black envelopes do not establish complete dissolve/title/audio envelopes. A calibrated overlay/audio/boundary experiment and the creator/footage-family-disjoint reference evaluation remain required. No new model dependency or weight was adopted without that evidence. The prior local FFmpeg/PySceneDetect diagnostic remains diagnostic evidence, not a production detector benchmark.

## Migration and recovery

Room version 3 migrates versions 1 and 2 additively. Source and segment evidence fields gain conservative defaults; existing rows do not become verified by migration. The original `footage_ledger`, revocations and legacy seen-ID review records remain. New execution and watched-span tables are separate. WAL with `synchronous=FULL` is configured for the production repository. No destructive fallback is used.

Old whole-window reservations cannot safely be reduced from first/last rendered extrema, which may bridge seeks or interrupted progress. Those old windows remain conservatively blocked. The implementation prevents new waste; it cannot safely recover previously excluded hours without independent viewing evidence. Do not clear the database to manufacture unseen footage.

Before a physical-TV upgrade, save a private, consistent backup of `approved_footage.db` and its WAL/SHM files together with preferences while the app is stopped. Install the same debug package with `adb install -r`; never uninstall or clear data as an upgrade step. Keep backups and signed playback URLs private.

The older APK does not understand Room version 3. Roll forward with a compatible fix after any new playback. An older APK plus a pre-upgrade database backup would discard subsequent watch evidence unless the new spans and uncertain allocations are conservatively migrated too. A blind downgrade/database restore is not a no-repeat rollback.

## Prepared Kaggle workflow

The private review artifacts under `release-review/architecture-gap/` contain a 48-source review config, separate CPU discovery and native-audit worker bundles, and kernel metadata with `enable_gpu=false`. Preparation does not push a kernel. The configured example remains a placeholder, not a verified current model/quota entitlement. Each batch is bounded to 100 jobs and two hours; remaining work and attempts stay in SQLite/checkpoints. A full 48-source review will require multiple batches and actual free-project admission measurements.

Reprepare without dispatch:

```sh
python3 scripts/reaudit_provisional_seeds.py --config curation/cloud/example-config.json --output release-review/architecture-gap/legacy-review --dry-run
python3 scripts/push_kaggle_curation.py --config release-review/architecture-gap/legacy-review/reaudit-config.json --output release-review/architecture-gap/kaggle-cpu-review --stage discover --dry-run
python3 scripts/push_kaggle_curation.py --config release-review/architecture-gap/legacy-review/reaudit-config.json --output release-review/architecture-gap/kaggle-audit-review --stage audit --dry-run
```

Before a future isolated trial, verify one account, workload eligibility and dependency licenses, available CPU resources and a private checkpoint destination. Supply secrets through Kaggle Secrets. Verify the current official Gemini contract, actual free-project model/revision and RPM/TPM/RPD/video allowance, clipped/count-token accounting and disabled billing before native audits. CPU discovery does not require a Gemini key. Do not stop, restart or overwrite existing jobs. If a GPU experiment becomes justified, first verify the remaining balance/reset within the reported 30 hours/week. Colab remains optional.

Test remote termination recovery in an isolated private test dataset/output batch, verifying the receipt, artifact checksum, SQLite integrity, attempts, cached request identities and resume behavior. Existing offline checkpoint tests are not proof that remote Dataset persistence has succeeded with this account.

Validate a completed batch without publishing:

```sh
python3 scripts/fetch_curation_results.py --input /path/to/completed-factory-output --output release-review/architecture-gap/staged-catalog --dry-run
```

Ingest into that staging directory, inspect rows/evidence/review inventory and validate the manifest/gzip invariant. Only after representative quality/boundary evaluation should the same publisher promote a reviewed generation into bundled assets or an installed catalog. Copy all immutable generation/evidence files first and atomically promote `current.json` last. Do not edit the lightweight JSON alone. Offline test fixtures never enter this path.

## Verification and remaining gates

Final checks passed: 414 JVM tests, 31 isolated Android instrumentation tests, 29 cloud Python tests and 34 curation Python tests. Both debug APK assemblies passed. The [machine-readable report](playback-curation-gap-verification-2026-10-03.json) records artifact hashes and measurement kinds. Verification includes independent interval subtraction/partition oracles, preserved legacy bounds, multiple islands, bad-middle/theme-change refinement, exact audit/cache identity, retryable failures, canonical alias rejection, single-writer interrupted publication, Room migration/reopen/recovery, concurrent allocation, ordered finalization, seek holes, live category counters, saved scaling and native color settings. Synthetic Media3 decoder/audio-sink timestamps verify clipping, non-keyframe starts, seeking and speed; they do not measure optical display frames or audible final samples.

Remaining measurements: free-project and remote checkpoint access; a creator/footage-family-disjoint annotated reference set including late intros, persistent watermarks, dissolves, difficult audio, ambiguous quality and clean islands beyond hour one; actual TV stop/drain/fade, rendered-first/last-frame, seeking/buffering/speed, aspect ratio and color; and Projectivy host observations. Compare both approaches under the same 180-second acceptance policy and confirmed budget, reporting unique exceptional minutes delivered, time to first approval, theme precision, false rejection, boundary contamination, retrieval/audit latency, GPU usage, API consumption, retries and manual intervention. These live metrics remain unmeasured. Passing software tests does not prove pristine footage or performance gains.
