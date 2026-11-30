# Whole-source open-model inspection

Date: 11 October 2026. These changes implement resumable whole-source experimental inspection. They do not demonstrate equivalent accuracy to Gemini, certify pristine footage, or publish approvals.

## Problem and change

The earlier CPU runner persisted a complete source plan but restarted at its first window. Its 420-second admission limit and two repeated clock probes consumed the budget before later sources. The GPU runner accepted only an independently selected 180-600-second nomination. A collection of short successful responses could not substantiate a whole-video review.

CPU screening now resolves all sources, checkpoints all measured-duration plans, and fairly schedules unattempted ranges across sources. A batch admits at most eight native-frame windows, stops admission after 1,100 seconds, and retains the 1,800-second child deadline. No GPU/model dependency is installed in this stage. Source clocks and measured brightness envelopes are retained. Completed private output receipts can be supplied using `--resume-output`; successful compatible records are retained, unexamined ranges precede retry attempts, and each source window has at most three attempts per frozen request identity. A failure defers that source during the batch and imposes a 15-minute retry cooldown. It does not reject its content or imply that later footage is useless.

The new version 2 audit plan covers `[0, measured duration)` rather than a clean nomination. Twenty-second model requests have overlapping context and disjoint core ownership. The final window is aligned to the actual source tail, including fractional milliseconds. Both focused defects/audio and temporal subject/aesthetic heads are required throughout the source. Version 1 nomination contracts remain supported separately.

Compatible completed model reports can be carried from a checksum-verified private output. They are reparsed, tied to the exact plan and frozen model/code/runtime, and labeled historical evidence rather than fresh-media cache hits. Missing and retryable tasks remain explicit. Unattempted tasks run first. Invalid responses await adapter refinement, and operational attempts are bounded. Historical inference, tokens and decode counters are excluded from the next batch's resource totals.

Audio now uses an integer `1/16000` source clock after resampling. Every audio block must join the preceding block without gaps or overlap, and the full sample count and endpoint mapping must agree. Whole-source audiovisual coverage requires source-clock evidence, a waveform hash, and actual processed audio features for every required subdivision. Visual responses alone cannot satisfy that claim. Model issue indices, native cut points, brightness valleys and contradictory theme descriptions also produce a timestamped reinspection queue with eight seconds of context on either side. These entries are explicitly planned, not executed or verified exclusion envelopes. Supplying audio is still distinct from independently proving speech absence or audio cleanliness.

## Local verification

`python3 -m unittest discover -s tests -p 'test_open_model*.py'`: **152 tests passed**. These are lightweight Python tests with generated fixtures and mocked cloud transports. No local media decoding or model inference was performed.

New regressions cover exact core ownership and context seams beyond hour one, fractional tails, attempts to omit source endpoints, invalid or altered historical responses, model/code cache invalidation, historical resource counters, bounded failure retries, audio gaps despite nominal sample counts, and two resumed CPU batches. The two-batch fixture executes the real CPU control flow with mocked media calls: eight unique windows in the first batch, four remaining windows in the second, twelve unique calls overall, zero invented approvals. Receipt corruption prevents preparation of a resume package.

## Cloud experiments and operating commands

Use the existing private notebook `naveeneppalapally/aerialviews-cpu-library-inspection`. Do not create another notebook or run competing submissions. Dispatch checks its terminal state and live free quota, writes an intent receipt before submission, and prevents repeat dispatch of the same attempt. Download and verify terminal outputs before pushing another version because the installed CLI output API downloads the latest version.

Version 38 was dispatched as a CPU batch, with no model/GPU request and a 2,700-second server cap. Its runner identity is `a21c54e12eee12c416381c2be529027d30ff00aa8717acc17bb4de1f124cd1dc`. It completed normally in 770.174 seconds, with all 21 output files checked against the receipt and the exact executed runner. Native records rederived the source summaries. Eight successful windows fairly covered `[0,717000)` ms in each of the two longer sources, or 23.9 unique minutes of coarse native video inspection. Later ranges remain explicit: three Saskatchewan and six extended-Alaska windows. The 127-second source was deferred under the product minimum, without a content blacklist. GPU account usage remained 5.6360725 hours, so this CPU batch charged zero additional GPU allocation. Saskatchewan nominations are `[292,255004)` and `[260177,717000)` ms; they require boundary/audio/visual review and are not approved intervals. The examined Alaska prefix produced no nominal long gap under these detector leads, and the unexamined remainder remains pending.

Version 39 was dispatched to the same private notebook after version 38 was terminal, fetched and verified. Its whole-source Saskatchewan plan covers **1,121 seconds**, with **126 required requests** across the two heads, no synthetic requests, and no publication. The CPU receipt providing source metadata is version 34's verified historical output. Its nomination is deliberately not treated as proof of a clean whole source. The child is capped at 6,300 seconds and the server at 7,200 seconds. Before weights are downloaded, a real-source frame/audio decoder preflight records source clocks and measured latency. A decode or transport failure defers later windows rather than repeating the same fault throughout the source. A partial batch must resume pending tasks; it cannot claim full coverage. This time cap is a resource limit, not a first-hour source restriction.

```sh
python3 scripts/inspect_open_model_pilot.py --attempt release-review/open-model-review-20261010/attempt-38
python3 scripts/evaluate_open_model_pilot.py --root release-review/open-model-review-20261010
kaggle kernels status naveeneppalapally/aerialviews-cpu-library-inspection
python3 scripts/inspect_open_model_pilot.py --attempt release-review/open-model-review-20261010/attempt-39
python3 scripts/evaluate_open_model_pilot.py --root release-review/open-model-review-20261010
```

The CPU resume package originally prepared in attempt 40 was preserved as `queued-cpu-resume-after-38`, without dispatch. Version 40 now runs the corrected whole-source GPU audit. See [the delivery correction and challenger report](open-model-delivery-challenger-verification-2026-10-11.md). The preserved CPU package is not dispatched. It contains the eight actual version 38 window records under their own verified subset receipt and retains the exact version 38 CPU runner/helper identity. A packaging bug exposed by the real output receipt was fixed: verified text logs are authenticated but not parsed as JSON records.

To resume CPU work, prepare a new attempt with `--backend cpu --resume-output <verified-output-directory>`. To resume GPU work, prepare a new attempt with the same exact `--candidate-plan`, the same frozen processing contract, and `--resume-output <verified-output-directory>`. Use a fresh attempt directory and submit only after the previous run is terminal and fetched. Never overwrite an attempt containing a dispatch receipt.

## Remaining gates

The current E4B model remains unqualified for automatic pristine approval. Version 37's toy block themes were correct in only 5/16 cases and toy aesthetics in 1/4; these are not real-footage precision measurements. Its detector comparison missed a nonblack dissolve. Whole-source sampling is not continuous frame-perfect visual inspection. Native-detail overlays, independent audio checks, dense transition/context reinspection, footage duplication, inward boundary trimming, and a creator/footage-family-disjoint real reference evaluation remain necessary. No newly approved exceptional minutes have been produced.

YouTube does not provide an immutable revision proof in this adapter. Historical CPU diagnostics and carried model reports cannot independently certify the current source revision. Exact decoding hashes are required for fresh inference cache reuse. Completed output resumption is implemented; remote recovery after abrupt server termination remains unverified. No Gemini key, billable request, catalog publication, raw media persistence, APK build or TV deployment is involved in these changes.

The observable target is documented video input, timestamps, visual/audio evidence and selective reinspection. Google's [video understanding guide](https://ai.google.dev/gemini-api/docs/video-understanding) describes static 1 FPS sampling and agentic selective timeline exploration. Its proprietary weights and internal implementation remain unavailable, so equivalent quality requires empirical evidence, not an identical FPS setting.

Latest verification: version 39 exposed a bot challenge on repeated metadata admission and a preflight/report classification bug. The [follow-up report](open-model-delivery-challenger-verification-2026-10-11.md) records the verified outcome, corrections, 163 passing tests, and the active version 40 run. Earlier test counts above remain the evidence recorded for that phase.
