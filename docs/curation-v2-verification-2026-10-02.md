# Local release review: AerialViews+ next curation

The integrated implementation is locally verified and prepared for review. It is not a production-proven curation system. No approved real footage, pristine URLs, aesthetic scores or live performance gains were invented. The existing live catalog and Kaggle jobs were not changed.

## Reviewable phases

| Phase | Delivered code and local evidence | Remaining measurements |
| --- | --- | --- |
| Segment/state/audit correctness | Independent source/segment contracts, strict thematic responses, full subdivision coverage, exact cache identity, shared quota admission, bounded retries and killable transport | Actual free-project model compatibility, source clock and video/token allowance accounting |
| Candidate screening/discovery | Supported creator upload inventories and collection metadata, persistent outcome/cooldown state, full-source PTS cut leads, verified-envelope island harvesting, optional reusable reference ranker, persistent cross-source shot copy-review index | Full representative AV comparison of motion/audio/overlay/reference/copy diagnostics and artifact licenses; dense boundary review remains mandatory |
| Publication/Android | Exclusive immutable publisher with parity/checksums/rollback/revocations; additive Room source/segment/footage ledger; approved-only theme playlists and exhaustion; timeline clipping and enrichment/history safeguards | Production TV display pixels, audible tail samples, buffering, fades, composition/color and positive permitted-delivery integration |
| Recovery/evaluation | Actual process-crash recovery, interrupted publication, bounded checkpoint retention, mocked remote hash/version receipts; finite resumable Kaggle worker and non-dispatchable review bundle; disjoint/matched-budget evaluator | Live private Dataset termination/recovery and reviewed footage reference evaluation |

## Passed verification

- 34 v2 Python regressions. These cover clean islands sharing a source, bad middle sections, short montage rejection, complete dissolve envelopes and post-trim duration, later-than-hour-one mappings, theme seams, contradictory/missing/incorrect timestamps, actual usage/completion, exact cache settings, quota/API operational states, cancellation, crashed-job recovery, copy-review ambiguity, immutable publication/revocation and remote receipt corruption.
- 16 retained full-video helper tests, plus `verify_review_v2_fixes.py` static/helper checks. These preserve old fixes; their first-hour and heuristic timestamp behavior is deliberately absent from v2.
- 400 Android JVM tests, zero failures/errors/skips, including new canonical interval/theme/minimum/bounds and metadata-enrichment regressions.
- 7 selected Android TV API 34 tests in a disposable local emulator, zero failures. They exercise decoded video-frame and audio-buffer-start timestamps for a synthetic non-keyframe clip, seeking/speed, Room reopen/reupload history, legacy-cache refusal, blocked Projectivy bootstrap/export, and retained media-source construction tests. Full legacy end-to-end instrumentation expectations were preserved, not represented as a passing production test suite.
- GitHub debug and instrumentation APKs build offline. Packaged JSON/gzip hashes and equality pass; v2 approvals are empty, the legacy JSON is retained, and the generated synthetic MP4 is excluded from the application APK.
- A review workflow bundle builds without account access and records `dispatch_ready: false`. No upload or dispatch is performed. A future worker needs a private checkpoint destination and mounted permitted inputs before execution.

Commands and release/migration steps are in [the operating guide](curation-v2-operating-guide.md). Exact local counts and artifact checksums are in [verification JSON](curation-v2-verification-2026-10-02.json). The prepared GitHub debug artifact is version 1.3 / code 105; beta flavor naming is 1.3-beta1. APKs and the review-only workflow ZIP are under ignored `release-review/`.

## Measurement limits

| Requested outcome | Current evidence |
| --- | --- |
| Unique exceptional approved minutes | Zero new certified real-footage approvals; legacy 182.018 nominal hours are not v2 evidence |
| Unique exceptional delivered minutes | Unmeasured; reservations/first-last observations are not continuous-delivery proof |
| Time to first real approval | Unmeasured |
| Theme precision, false rejection, boundary contamination | Unmeasured on real held-out footage; synthetic assertions only |
| Retrieval/audit latency, retries, manual intervention | Regression behavior verified; no matched live performance sample |
| GPU usage/API consumption | No Kaggle GPU dispatch or live Gemini request in this task; actual remaining allowances are unknown |
| Detector CPU measurements | One synthetic 20-second clip: FFmpeg 0.220 seconds and AdaptiveDetector 0.470 seconds; both detected the 6-second cut and missed the 12-14-second dissolve |
| Additional model benefit | Not demonstrated; no production model or weight was newly adopted on the strength of synthetic tests |

The reference manifest is empty. The proposed 60-window, four-class creator/footage-family-disjoint collection is a target, not an existing dataset. Current/proposed methods must use the same 180-second policy and actually confirmed resource budgets. Approved and delivered interval metrics are separate; family labels alone do not establish footage duplication, and operational uncertainty does not count as a content rejection. Freeze calibrated thresholds before held-out evaluation and include difficult negatives and clean islands beyond hour one.

Release remains gated on permitted audiovisual originals/custom delivery, independently reviewed references, actual Kaggle eligibility/balance/reset and artifact licenses, one billing-disabled Gemini project's current model/quotas/native clock/probe allowance accounting, the live isolated private Dataset recovery experiment, and rendered AV checks on the intended TV hardware. Account absence did not prevent implementation, offline tests or release preparation. No production claim follows from the passing software tests.
