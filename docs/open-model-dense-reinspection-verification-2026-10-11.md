# Dense open-model reinspection implementation

Date: 11 October 2026. The implementation is prepared and locally tested. The CPU trial described here has not run on Kaggle. No pristine interval, complete exclusion envelope or improved detector accuracy is certified.

Follow-up: [the nonblack blend experiment and normalized-resume correction](open-model-blend-reinspection-2026-10-11.md) update the undispatched CPU package with a separately measured synthetic control. The current lightweight suite passes 190 tests; the 183-test count below records the earlier implementation milestone.

## Implemented path

`curation/cloud/dense_reinspection.py` provides the next stage after the sampled model heads. It prepares transition contexts from authenticated output receipts, either reparsing the model-to-source observation mappings or rederiving native detector and brightness leads. Model-proposed times never become playback bounds. Nontransition checks, such as logos, themes and speech, remain pending for their appropriate inspection stage.

Its nomination adapter additionally schedules native coverage throughout each sufficiently long sampled nomination, even when the model reports no defects. Those tasks are labeled pipeline coverage requirements, not invented observed defects. They preserve the nomination identity and do not concatenate disconnected thematic islands. Empty transition plans cannot dispatch a pointless notebook run.

Overlapping contexts from the same source share measured work within a 36-second context cap. Disconnected contexts remain separate. Decoding uses at most 20-second windows with two-second overlap, including fractional tails and offsets after hour one. The cap bounds a batch's memory use; it does not restrict where in a source useful footage may occur.

The cloud worker compares FFmpeg scdet 10, PySceneDetect Content 27, Adaptive 3/min-content 15 and Threshold 12 using every decoded frame of the selected delivery stream. PySceneDetect minimum scene length stays at one frame. Detector points must correspond to measured native timestamps, every frame has brightness evidence, and native clock gaps fail coverage validation. The 320-pixel proxy preserves display aspect without padding. Stream geometry and color declarations are retained; native 4K overlay/detail and HDR rendering are explicitly unqualified.

Metadata is admitted once per source per batch, with handles remaining in RAM. There are no raw video/frame files, embedded credentials, Gemini requests, GPU model packages or CPU inference fallbacks. Completed windows, actual attempts, failed attempts and source transport cooldowns persist in JSON outputs with checksums. Missing work remains pending. Source-access failures are bounded at three consecutive resumed attempts across different window identities, with cooldowns and no content blacklist. Successful measured delivery clears the consecutive transport-failure count. Unattempted contexts precede retries.

Resume requires exact plan, runner, helper, source-session, detector and runtime identities. Retained records are reparsed and their native measurements revalidated; logs are checksum-verified but never parsed as JSON manifests. Carried work is identified as historical evidence and not charged as fresh decoding. This proves the software resumption contract; abrupt container termination and independently persisted remote recovery remain untested.

Fresh attempt latency is measured with the monotonic clock, separately from historical records and whole-job setup. Metadata admission attempts are counted independently of reused handles. The verifier reconstructs these counters and measured durations from raw window records. GPU model and Gemini request counts remain zero for this CPU stage; no throughput gain is claimed before its cloud trial.

`scripts/prepare_open_model_pilot.py --backend refine` builds a private CPU-only update to the same existing Kaggle notebook. `scripts/inspect_open_model_pilot.py` checks executed identities and rederives completed/pending state from raw native evidence. The evaluator reports the detector stage separately from model responses, approvals and pristine metrics.

## Actual inputs and prepared trial

Version 37's already authenticated real detector comparison records a brightness valley at `[255004,260177)` ms. FFmpeg did not flag a cut there; the tested PySceneDetect methods supplied nearby frame-attached leads. These are actual observations, not complete defect envelopes or ground truth for a nonblack dissolve.

The prepared plan merges those five overlapping leads into one `[247004,268177)` ms context, requiring two windows. Preparation is at `release-review/open-model-review-20261010/queued-dense-reinspection/package`. It is undispatched, with a 1,800-second child deadline and 2,700-second server cap. No model is loaded by this CPU backend.

The same adapter was exercised locally against authenticated model outputs: version 36 yields one transition context at `[247000,268000)` ms with five base audit tasks still pending; version 39 yields one initial native-cut context at `[0,8292)` ms with 124 base audit tasks pending. Their original outputs and receipts were not modified. Derived plans are retained separately for inspection.

## Verification and operating order

The lightweight suite passes **183 tests**. Eleven new tests cover bounded overlapping windows, later-than-hour-one offsets, context compaction, coordinate/identity mistakes, native gaps, detector-point mapping, short-cut configuration, private CPU packaging, local execution guards, exact mocked two-batch resumption, three failed source admissions across different windows, distinct inaccessible/infrastructure/coverage states and full native coverage despite sampled defect absence. Fixtures do not establish detector sensitivity, model quality or remote termination recovery. No local decoder, GPU model or dependency installation ran.

The active version 40 GPU source audit remains unchanged. It must finish, its outputs must be fetched and all identities/receipts checked before another notebook push. Resume missing whole-source tasks under the frozen request identity. The prepared CPU transition trial and Qwen visual comparison then supply separate measurements; neither may overlap the active notebook run or write production results.

```sh
python3 scripts/dispatch_open_model_pilot.py \
  --package release-review/open-model-review-20261010/queued-dense-reinspection/package
python3 scripts/inspect_open_model_pilot.py \
  --attempt release-review/open-model-review-20261010/queued-dense-reinspection
```

These commands are prepared deployment steps, not a statement that dispatch occurred. The dispatcher checks the authoritative terminal job state and free-account quota before mutation. Final checks must use the package's current frozen hashes, not earlier draft hashes.

Open-model audio qualification, native-detail overlay review, nonblack dissolves, aesthetic/theme accuracy on independent real references, complete contamination envelopes, post-trim duration, duplicate footage and abrupt remote checkpoint recovery remain release gates. Detector comparisons still produce zero approvals and zero exceptional minutes delivered. No live catalog, APK, TV or unrelated job was changed.
