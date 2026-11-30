# Playback and curation gaps: research and proposed decisions

3 October 2026. Research only. This report inspects the current uncommitted Android/cloud implementation, revisits the three earlier curation research documents, reviews primary documentation, and runs synthetic interval/geometry diagnostics. No application code, APK, TV state, live catalog, cloud job or API account was changed. Ponytail is disabled.

The main finding is that restored streaming and clipping do not yet deliver the intended curated, bounded, permanently unseen experience. The catalog, viewing scheduler and history currently use the same interval for three different purposes. Separate the source, verified clean island, selected playback portion and observed playback spans. Re-audit the existing inventory before expanding discovery. Keep presentation choices independent of content approval.

The [evidence record](playback-curation-gap-evidence-2026-10-03.json) captures the base commit, hashes of the inspected worktree files, primary sources and an existing device snapshot. The [diagnostic results](playback-curation-gap-diagnostics-2026-10-03.json) are explicitly synthetic/analytical. Findings below are current observations; decisions are proposals; physical-media validation remains an experiment. Earlier research describes its own historical baseline and must not be mistaken for the current implementation.

## Inspected baseline and confidence

Base commit is d132aa78a7f5d44c7c06be15c304c78172de92e3, with substantial pre-existing uncommitted work. The active path is YouTubeMediaProvider -> CuratedRepository -> NewPipe -> merged audio/video ClippingMediaSource -> VideoPlayerView. Discovery/auditing lives in curation/cloud and runs separately from the TV. Neither worker was executed for this research.

The current bundled generation contains 48 windows and 182.018 nominal hours. Thirty-five windows exceed eight minutes. The evidence sidecar labels 26 LEGACY_PROVISIONAL and 22 LEGACY_REVIEW_REQUIRED, with zero AUTOMATED_AUDIT_APPROVED entries. These statuses do not establish that every source is bad. They establish that the new approval contract has not validated this inventory. Five explicitly retained legacy windows are shorter than the 180-second new-approval minimum.

An existing copied TV database passes SQLite integrity_check and contains 31 reservations covering 87.044 nominal hours. Its recorded first/last progress spans sum to 1,373.867 seconds; that is not a measurement of actual watched time, because seeks, buffering and visibility are not represented by extrema alone. One roughly ten-hour reservation has only about 62 seconds between its recorded extrema. The snapshot may have been copied during playback, so integrity success is not proof of an atomic export. It is corroborating evidence for the source-code finding, not a live benchmark.

The previous installed-build verification records three first frames at 1920x1080 on the 1280x720 MiTV, with BT.709 SDR metadata, and remote skip transitions without a new crash. Its 408 JVM tests and 19 selected emulator tests establish useful playback contracts. They do not prove hours-long uninterrupted playback, pristine footage, arbitrary aspect ratios, optical color accuracy, or timestamp-based recovery after power loss.

| Gap | Current inspected behavior | Consequence and confidence |
|---|---|---|
| Approval eligibility | YouTubeCatalog.readGeneration retains legacy rows; ApprovedSegment has no audit-status field. CuratedRepository.playlist filters themes/history but not completed approval status. | Unreviewed footage is eligible. Confirmed code/catalog finding; reported watermarks/intros were not independently visually re-audited here. |
| Eight-minute selection | VideoPlayerHelper.calculatePlaybackParameters returns the entire approvedEndMs-approvedStartMs span before evaluating duration preferences. TV preferences were eight minutes and segment mode. | Hours-long windows can play in one session. Confirmed code/preference finding, not an hours-long playback measurement. |
| Reservation scope | reserve stores the whole catalog interval before preparation/rendering; any overlapping reservation removes the entire segment from the next playlist. | Early skip or preparation failure can exclude hours never shown. Confirmed code and snapshot finding. |
| Watched interval representation | footage_ledger stores reservation bounds and first/last extrema, not disjoint spans or a finalization state. | Forward-seek gaps cannot be distinguished from viewed footage. Confirmed schema limitation. |
| Finalization and asynchronous ownership | Progress is posted asynchronously; pause/stop/release remove polling without an awaited final history transaction. onRenderedFirstFrame refers to mutable current state; poll writes use a captured ID, but no session close protocol exists. | The last checkpoint can lag output; late callbacks or stale jobs need explicit ownership. Risks inferred from code, requiring race/termination tests. |
| Footage identity and revisions | Lightweight parser assigns footageId and revision from the YouTube source ID, returning empty revocations. Detailed identity/revision/evidence exists elsewhere but is not fully retained in Room. | Cross-ID reuploads and changed source timing are not reliably reconciled. Confirmed representation gap; no copy-detection accuracy claim. |
| Display policy | Catalog setVideo passes a null scale to FIT and ignores the saved crop preference. Legacy playback can force crop; portrait rotation remains a separate path. | A user cannot apply the restored crop preference consistently to catalog footage. Actual distortion on a particular clip remains unverified. |
| Defect inspection | CPU stream inspector decodes video at width 320, uses scdet and blackdetect, and excludes audio. Native audit supplies separate audio/visual judgment. | Dense inspection alone cannot certify small overlays, narration, arbitrary dissolves or pristine aesthetics. Confirmed implementation limits. |
| Salvage after audit failure | approvals requires every subdivision and the same sustained theme set across the candidate. Failure excludes that candidate; no automatic independently refined re-harvesting stage follows the failed audit. | A broad candidate with a late intro or theme change can lose useful sub-islands. It does not automatically blacklist the source. Confirmed control-flow gap. |
| Re-audit coverage | reaudit_main selects only seeds whose description marks them provisional. | The other 22 review-required entries are omitted from that entry point. Confirmed script finding. |
| Legacy replacement | catalog.merge retains old broad rows while adding newly bounded islands; its validator rejects overlapping intervals for the same source. | Refined approvals inside an existing legacy window cannot be merged as-is. Confirmed with a pure synthetic eight-hour-row/six-to-fifteen-minute-island counterexample; nothing was published. |
| Failure versus exhaustion | FootageUnavailable covers overlap, stale metadata, preference mismatch, revocation/missing segment; loading errors can display the exhaustion text. | No unseen footage can be reported for reasons other than genuine inventory exhaustion. Confirmed error-model/UI gap. |
| Projectivy ownership | Launcher receives direct URLs with time fragments and can fall back to legacy bootstrap. This path does not call the app's rendering-history protocol. | App Media3 bounds/history do not establish launcher behavior. Confirmed separate renderer path; physical host behavior remains unverified. |

Key code: [catalog parser](../app/src/main/java/com/neilturner/aerialviews/providers/curated/YouTubeCatalog.kt), [repository](../app/src/main/java/com/neilturner/aerialviews/providers/curated/CuratedRepository.kt), [Room schema](../app/src/main/java/com/neilturner/aerialviews/providers/curated/CuratedDatabase.kt), [player helper](../app/src/main/java/com/neilturner/aerialviews/ui/core/VideoPlayerHelper.kt), [player view](../app/src/main/java/com/neilturner/aerialviews/ui/core/VideoPlayerView.kt), [screen controller](../app/src/main/java/com/neilturner/aerialviews/ui/core/ScreenController.kt), [CPU factory](../curation/cloud/factory.py), [inspection](../curation/cloud/youtube.py), [re-audit selector](../curation/cloud/commands.py), [Projectivy](../app/src/main/java/com/neilturner/aerialviews/services/projectivy/WallpaperProviderService.kt).

## Decision 1: separate approval from a viewing portion

Retain four records with distinct owners:

| Record | Authority and essential data |
|---|---|
| Source | Stable platform identity, true duration, creator/provenance, content/timeline revision and delivery adapter. Signed stream URLs are ephemeral delivery data. |
| Approved island | Pipeline-owned absolute bounds, sustained themes, quality tier, inspection/audit identity and revocation state. No disconnected shots are joined. |
| Playback execution | Immutable execution ID, device/session owner, approved island reference, selected absolute bounds, canonical mapping, presentation choice and recovery state. Duration preferences narrow these bounds. |
| Watched spans | Half-open canonical footage intervals, plus source coordinates and execution identity, with disjoint gaps retained. A reservation is not a claim that footage was watched. |

An island can exceed eight minutes without requiring a new Gemini audit for every viewing portion, provided the entire island has valid coverage and the selected portion stays inside it. Subdivision must retain the proof chain. Cropping, changing themes or renaming a segment cannot manufacture new unseen footage.

The existing clip-after-audio/video-merge approach is useful and should remain. Narrow it to the selected portion while preserving source-offset mapping. Media3 documents a single-period requirement for the wrapped source, so transport compatibility and exact endpoints must be checked for the resolved rendition instead of assumed from its URL. An incompatible or stale stream is an operational failure, not evidence that a portion was watched or that inventory is exhausted. [ClippingMediaSource](https://developer.android.com/reference/androidx/media3/exoplayer/source/ClippingMediaSource).

The five-field catalog can remain an interchange payload. Its verified sidecar and manifest must carry approval status, all co-primary themes, source revision, canonical mappings, inspection/audit references and revocations into the app database. JSON/gzip hashes prove byte integrity, not audiovisual quality. The active sidecar must be content-addressed and verified alongside the catalog; evidence-only updates can change eligibility even when catalog bytes are unchanged.

Keep legacy rows for migration and review, with a visible Legacy/unreviewed distinction. Recommend an approved-only pristine playlist, with an audited bootstrap required before rolling that behavior out. Do not silently relabel legacy hours as verified or unexpectedly empty the user's installed library during migration. Catalog hours, verified unique hours and currently eligible unseen hours should be separate counters.

Publication needs a source-scoped replacement transaction: move a superseded broad legacy window into the retained review inventory, install its independently approved islands, and preserve the old evidence/history. Separate legacy and approved lanes so retaining the original 182-hour inventory does not block overlap validation for newly refined approvals. Count capacity by interval union within the appropriate status; retaining both representations must not double-count footage. Existing wide reservations remain a separate migration problem and must not be erased merely because the source acquired better audit evidence.

## Decision 2: select from the interval difference

Use half-open intervals [start,end) in explicitly named source and canonical clocks. Compute:

    available = approved canonical islands
                minus watched spans
                minus unresolved armed executions
                minus active reservations
                minus revocations

Select one contiguous eligible remainder and a duration at or below the user's eight-minute default. Never concatenate disconnected remainders. Reserve that exact portion transactionally after rechecking current approval, revision, theme and history. Preloading resolves transport only; it must not consume inventory or change the immutable selection.

Synthetic example: approved [04:15,18:30), first portion [04:15,12:15), second portion [12:15,18:30). On a confirmed clean stop at 07:00, finalize the actual continuous prefix and return the unused portion to availability, applying a measured conservative guard for output uncertainty. This is a proposed protocol; current code does not implement it.

A forward seek closes the span before the seek and opens a new span after the landing frame. Do not bridge that gap with MIN(firstRendered)/MAX(lastRendered). Pauses and buffering do not add wall-clock time to footage consumption. Source time is selectedStartMs + verified clip-local time; canonical time uses the published mapping. Nonlinear/reordered compilation mappings must be piecewise and split selections at mapping boundaries. Missing or uncertain mappings do not justify declaring two similar landscapes copies.

Keep 180 seconds as the approval minimum, with 300+ preferred, as the product policy. The proposed initial scheduler also chooses new portions of at least 180 seconds. This interpretation must be explicit: the approval minimum and a short resumption after user interruption are different policy questions. Preserve undersized unseen remainders as such rather than falsely recording them watched. Initial strict mode can mark them retained but too short until a separately documented resumption policy is chosen.

Look ahead to avoid avoidable fragments. Nine minutes can become six plus three instead of eight plus one. Eight minutes plus one millisecond can become five minutes plus one millisecond, then three minutes. Analytical feasibility checks show that every sampled contiguous length at least three minutes can be fully partitioned under a three-to-eight-minute policy. This is interval arithmetic, not proof of footage quality or a deployed scheduler. With a five-minute cap, a five-and-a-half-minute interval cannot be completely divided into portions each at least three minutes: that residue requires an explicit policy, not silent widening.

Retain one shared ledger per TV across themes, catalog refreshes and APK updates. Stop using random coarse masks for this route. Support source-coordinate overlap as a conservative fallback while canonical mappings mature. Cross-source no-repeat requires validated footage matching, not merely this schema.

## Decision 3: make interruption semantics honest

Room can group selection, overlap checks and reservation insertion in one transaction. This provides a useful coordination primitive; it does not make renderer events and database persistence atomic. SQLite documents recovery of committed transactions under its storage assumptions, not recovery of observations that were never committed. [Room transactions](https://developer.android.com/reference/androidx/room/RoomDatabaseKt), [SQLite atomic commit](https://www.sqlite.org/atomiccommit.html).

Proposed execution states are RESERVED -> ARMED -> PLAYING -> FINALIZING -> CLOSED, with separate failure and uncertain-abandonment states. Persist ARMED before authorizing any output. Bind every callback/write to the captured execution ID, immutable selected bounds and originating session. Do not read a newly selected global state from an old callback. An exclusive active execution prevents a screensaver and another renderer from selecting the same interval concurrently.

During normal playback, collect contiguous spans and checkpoint in bounded batches, off the UI thread. At stop, skip, seek, transition or graceful release, first prevent further output, drain/capture the renderer/audio boundary, and atomically finalize the spans and release proven-unshown remainder. A proposed one-second checkpoint is an experiment parameter, not a proven worst-case loss or a guarantee.

Sudden power loss introduces an unavoidable uncertainty without a verified write-before-render frontier. Advancing a DB checkpoint only after display can replay the uncommitted tail; permanently consuming the entire source avoids replay by wasting huge amounts of unseen footage. Recommend strict initial recovery: an unclean ARMED execution quarantines its remaining selected portion, bounded by the user's cap, not the parent hours-long island. A demonstrably never-armed reservation can be released. Lease expiry alone must not free potentially displayed footage. Record abandoned potential minutes separately from watched minutes. Smaller uncertainty bounds require measured rendering/persistence coordination and fault tests before adoption.

Media3's video-frame metadata callback occurs before rendering; the first-frame callback is not a durable record of every displayed frame. Player isPlaying also excludes paused, buffering and suppressed states. Combine these signals with source timestamp mappings and visibility/audio state; do not label scheduled callbacks as optical proof. Include fade-in/out and source audio in the conservative consumption envelope. [Frame callback contract](https://developer.android.com/reference/androidx/media3/exoplayer/video/VideoFrameMetadataListener), [player events](https://developer.android.com/media/media3/exoplayer/listening-to-player-events).

The existing ledger cannot safely be rewritten as exact watched spans using only its extrema. It contains seek ambiguity and missing checkpoints. Preserve a backup and immutable legacy records; migrate uncertain rows conservatively and expose recoverable review state. Do not wipe history to recover nominal hours. A failed decoder with no persisted first-frame timestamp is not automatically proof that output never occurred.

## Decision 4: fill screen without deforming footage

Media3 FIT preserves aspect ratio with unused space when necessary. ZOOM preserves aspect ratio while cropping the image. FILL ignores the specified aspect ratio. Recommend FIT by default and an explicit Fill screen by cropping option honoring the user's preference for catalog items too. Do not use distortion as a quality fix. Cropping a watermark out of view must not turn a defective source into an approval. [AspectRatioFrameLayout](https://developer.android.com/reference/androidx/media3/ui/AspectRatioFrameLayout).

| Source, square pixels | FIT on a 1280x720 screen | Center-crop loss to fill 16:9 |
|---|---|---|
| 16:9 | 1280x720 | 0% |
| 4:3 | 960x720, side bars | 25% of original area |
| 2.39:1 | About 1280x536, top/bottom bars | About 25.6% of original area |
| 9:16 portrait | 405x720, side bars | About 68.4% of original area |

These are geometric calculations, not measurements of the reported problematic videos. Normal 16:9 filling every corner is not itself stretching. Effective aspect must include pixelWidthHeightRatio and rotation; coded width/height alone is insufficient. Existing PlayerView handles video-size information, while the app adds portrait transforms. Test those together and avoid duplicate transformations. [VideoSize](https://developer.android.com/reference/androidx/media3/common/VideoSize).

Use presentation suitability as a separate discovery/ranking signal: a beautiful portrait source can be unsuitable for a heavily cropped TV composition without being poor footage. Check baked-in bars, subject placement, circles/grid markers, horizon and edge landmarks. Preserve the native color path and resolution cap; do not restore an empty effects list or use saturation to conceal wrong transfer/range handling. The exact user-reported distortion still requires a reproducible clip on the actual TV.

## Decision 5: review the existing 48 sources before expanding discovery

1. Queue all 48 legacy/review-required sources, preserving provenance, historical rejection reasons and prior results. Reclassify operational historical failures separately from content rejection. Current provisional-only selection is insufficient.
2. Inventory source revision/duration and explicit examination coverage. Propose windows over the source, including after hour one. Budget-limited unexamined ranges remain pending, not globally rejected. Inspect overlapping chunk seams so an island crossing a proposal boundary is not silently lost.
3. Use native Gemini to locate promising intervals and report timestamped defects, sustained subjects and uncertainty. Public YouTube input is supported, but default sampling can miss brief events. Model-proposed times are inspection leads, not authoritative trims. [Gemini video understanding](https://ai.google.dev/gemini-api/docs/video-understanding).
4. Decode transient streaming pixels for inexpensive transition checks and promising-window inspection; no raw MP4 hosting/storage is needed. FFmpeg scdet and blackdetect remain the CPU baseline. Audio is currently absent from that inspector, and black envelopes are not complete dissolve/title/audio envelopes. Add calibrated overlay/audio checks and boundary refinement as experiments, then recheck duration. [FFmpeg filters](https://ffmpeg.org/ffmpeg-filters.html#scdet).
5. Compare PySceneDetect AdaptiveDetector on the same annotated footage; detect short cuts first and filter measured take duration afterward. Its scene-length parameter suppresses nearby detections, so setting it to three/five minutes would conceal short edits. The retained October 2 synthetic diagnostic found the known cut with both methods but established no production advantage or complete dissolve envelope. Do not add a required dependency from that toy result. [PySceneDetect detectors](https://www.scenedetect.com/docs/latest/api/detectors.html).
6. Audit every required subdivision of the final exact island, including audio, watermark/title persistence, aesthetics and stable primary/co-primary themes. Ordinary, unsuitable, uncertain and inaccessible outcomes remain distinct. A model response saying complete coverage records its sampled judgment, not original-frame proof. Timestamped visual evidence must support themes; discovery category/title is insufficient.
7. For a defect or theme change inside a broad candidate, queue independent envelope refinement and harvest/re-audit surviving islands. A late intro is handled wherever it occurs, not by skipping a fixed first 30 seconds. A persistent watermark makes affected intervals unsuitable; one bad interval does not establish source-wide unsuitability.
8. Publish only completed valid approvals through the coordinated publisher. Retain and surface failed attempts. A revocation or new source revision must invalidate stale selections and compatible proof reuse without resetting already watched footage.

OpenCLIP/reference matching can rank candidates but cannot prove absence of watermarks or edits. DGC is likewise not a pristine certificate. Neither is required for the first CPU/native-video trial. New models, weights and OCR/ASR dependencies require demonstrated benefit on difficult negatives and appropriate artifact licenses. Perceptual similarity should be checked over aligned shot sequences before assigning shared canonical identities; ocean/mountain resemblance alone is not copying evidence.

The account-confirmed free model, project limits and daily video accounting are not available in the example config. Verify those before a live trial, with billing disabled, one project and bounded retries. Do not infer API entitlement from Google AI Pro or assume that clipping/countTokens probes reduce the daily allowance. Official documentation describes project-level quotas and a free YouTube daily allowance; the account and exact request accounting still need measurement. [Gemini rate limits](https://ai.google.dev/gemini-api/docs/rate-limits). Kaggle CPU preparation continues independently; no current job should be restarted or kernel pushed for this research.

## Verification plan and release decisions

| Experiment | Required evidence and release decision |
|---|---|
| Interval planner | Shared-source islands; overlapping/touching watched ranges; forward-seek holes; all duration settings; post-trim minimum; fragmented/undersized remainders. Show eligible interval difference and exact selected subset. |
| Renderer geometry | Synthetic grids/circles and known-aspect material: 16:9, 4:3, 2.39:1, portrait, anamorphic and baked bars. Compare FIT/crop, portrait transforms, native color path and decoded resolution on actual TV. No deformed circles or undocumented crop. |
| Output and history | Verify first/last video and audible samples, clipped/source/canonical clocks, pause/buffering, seeks/speed, fades, clean stops and theme changes. Never bridge seek gaps or count wall-clock stall time. |
| Interruption recovery | On an isolated device/database, terminate before arm, after arm, after first frame, mid-checkpoint and mid-finalization. Restart and confirm no repeated selected footage, recoverable never-armed work and bounded explicitly recorded abandonment. Do not power-cut the user's TV for this test. |
| Concurrent/stale state | Dream/test/launcher requests, same-source sibling segments, catalog replacement, evidence-only update, revocation, late old callbacks and selection rollback. One transactional owner; no mutable-state attribution. |
| Audit quality | Creator/footage-family-disjoint exceptional, ordinary, unsuitable and ambiguous windows. Include tiny persistent/intermittent logos, intros after 30 seconds, speech after quiet starts, low-contrast cuts, full dissolves, changing themes, natural movement and clean islands beyond hour one. Review entire reference windows, not sparse thumbnails. |
| Cross-source repeats | Known originals/reuploads/cropped compilations and visually similar independent scenery. Evaluate mapping precision and false positive/negative rates before cross-ID history is treated as reliable. |
| Projectivy | Verify launcher interpretation of start/end, audio and actual frame callbacks. A URL fragment and app-side synthetic binder test are insufficient. If the host provides no trustworthy observation protocol, document a separate bounded conservative allocation mode; do not claim actual watched-span parity. |

Keep source inaccessible, transient extraction/API failure, stale approval, category mismatch, already-reserved conflict and genuinely exhausted inventory as separate states. An empty result should report its reason. Exhaustion must not select seen fallback footage. Retain existing bootstraps for migration/review, but a strict approved/no-repeat route needs a separately verified bootstrap and exhaustion contract.

Existing capacity summaries should additionally distinguish verified unique minutes, eligible unseen minutes, reserved/uncertain minutes, legacy hours and undersized retained fragments. Measure unique exceptional minutes actually delivered, cancellation/retry counts, retrieval/audit latency, CPU/GPU/API usage and interventions. Optical geometry and output correctness require physical checks; no software-test total establishes pristine quality.

Recommended implementation order after this research: first approval/status/identity contracts and bounded execution selection; then interval-ledger finalization/recovery and stale-callback protection; then consistent FIT/crop settings and typed failure UI; then the controlled all-48 re-audit and audited bootstrap; finally footage-family deduplication and Projectivy parity. Keep each stage reviewable with migration and rollback. Do not deploy an approved-only mode before it has actual approved supply.

## Work completed in this research

The standalone [diagnostic script](../scripts/research_playback_interval_diagnostics.py) checked 56,320 interval subtraction cases against an independent discrete-set oracle and 3,427 lengths for the proposed three-to-eight-minute partition policy. It also produced nine named synthetic scenarios, four analytical aspect-ratio examples, the current catalog inventory and a pure current-merger counterexample. It imports the inspected inert catalog module solely for the merge observation, never a worker or a publication entry point. Reproduce with:

```sh
python3 scripts/research_playback_interval_diagnostics.py \
  --output docs/playback-curation-gap-diagnostics-2026-10-03.json
```

These checks establish arithmetic properties of a reference proposal only. They are not app regression tests, footage results or crash-safety proof. The inspection/evidence JSON is a dated capture and is separate from reproducible diagnostic output. No new exceptional URLs, pristine windows, quality scores, performance improvements or quota savings are asserted. The unresolved gates are a representative audited reference set, verified free-project accounting, renderer/history interruption experiments, actual-clip distortion reproduction, conservative history migration, and Projectivy host observations.
