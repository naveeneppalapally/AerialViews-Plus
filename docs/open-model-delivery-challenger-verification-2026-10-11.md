# Whole-source delivery and visual challenger verification

Date: 11 October 2026. This continues the whole-source open-model implementation. It does not claim equivalent accuracy or internal operation to Gemini, pristine approval, or completed whole-source review.

## Measured version 39 outcome

The existing private Kaggle notebook completed version 39 in 405.109 seconds. All 142 output files passed checksum verification, with exact executed runner/helper/auxiliary identities. The decoder preflight supplied actual source frames and continuous audio on an integer source clock. The first `[0,20000)` ms window produced two EOS-terminated valid reports, one focused and one temporal. Their disjoint cores account for 18 seconds in both heads. All 124 remaining tasks are still pending.

The second metadata request, for `[18000,38000)` ms, returned `LOGIN_OR_BOT_CHALLENGE_EXIT_1`. This is captured diagnostic evidence, not an inference about an HTTP backend payload. One actual operational failure caused 123 further tasks to be deferred. It did not reject the source or assert that later footage is unusable. Whole-source audiovisual coverage remains false. The temporal report graded the supplied pictures ORDINARY and labeled them OTHER; these are model statements without independent real-footage ground truth.

Measured resource use: 14,020 input tokens and 497 output tokens across two generations; inference durations 42.965 and 38.258 seconds; decoder preflight 48.378 seconds; GPU account allocation increased by 0.117091 hours. Per-device allocated peaks were 11,487,880,704 and 14,220,996,608 bytes; reserved peaks were 12,855,541,760 and 14,663,286,784 bytes. These are process/account measurements, not GPU utilization or quality gains. Newly approved exceptional minutes: zero.

## Delivery admission fix

`curation/cloud/source_session.py` resolves source metadata once per batch and keeps delivery handles in RAM. Later windows reuse that admitted source snapshot. Each window still decodes its own measured frames/audio and records hashes and source clocks. Existing within-window tensor reuse remains separate.

Explicit URL expiry is respected with a two-minute inward margin, and session lifetime is capped at two hours. Expired handles require a later batch; the worker does not refresh in a retry loop. An initial metadata challenge fails admission and stops that source. No cookies, proxies, login substitution, extractor-account rotation or challenge bypass are introduced. Raw delivery URLs are not written into evidence. A reused metadata snapshot is explicitly not an immutable provider revision proof.

Deferred tasks now consume zero actual retry attempts. Source-session module identity is included in request and carried-evidence identity, and evidence from incompatible admission code is not silently reused. Version 39's two valid responses remain archived under their original contract. The corrected run uses fresh evidence.

The CPU batch from version 38 already resolved each source only once and successfully decoded eight native windows from the admitted handles. This supports the technical reason to avoid repeated metadata queries; it is not proof that every future YouTube delivery handle will remain accessible.

## Typed artifact and measurement fixes

The decoder preflight contains a candidate identity but is not a generated model response. A verifier originally attempted to read its nonexistent `synthetic` field. The shared artifact classifier now validates the preflight's bounds, hashes, waveform clock and nonapproval status, then excludes it from response scoring and resume inputs. Unclassified candidate-bearing artifacts fail validation. This prevents a same-ID preflight from colliding with the actual model report in a resume package.

Resource reporting distinguishes deferred operational states from nondeferred failures. Historical counters remain excluded from fresh work. Preflight decode latency is reported separately because both initial model heads reuse those already decoded inputs.

## Prepared Qwen visual comparison

A separate `curation/cloud/qwen_visual_pilot.py` tests Qwen3-VL-8B-Instruct against the four toy visual cases and four real windows used by version 37. It is prepared only, not run. It cannot establish whole-source coverage or audit audio. No audio features are supplied to this visual model, and its request identity states that explicitly. Visual results cannot become approvals.

The model is pinned to revision `0c351dd01ed87e9c1b53cbc748cba10e6187ff3b`; configuration SHA-256 is `5cd452860dc1e9c29dd71cc3cef7f39b338b7a40793f7a260655c2d3568f3661`. The pinned model card declares Apache-2.0; its README hash is `6d5d06e0c3f069097002445d30dce9ee107db3afaf15563f09e6df49b8dcb4d7`. A standalone LICENSE file was not available at that revision. Production license notices and workload eligibility still require review.

Primary implementation inspection found 36 text layers, three DeepStack injections into early text layers, untied embeddings, and a 16-pixel spatial patch with a two-frame temporal patch. The prepared placement keeps vision, embeddings and the first 17 text layers on GPU 0, and the remaining layers, final norm and untied output head on GPU 1. CPU/disk inference fallback is forbidden. Actual two-T4 fit is unmeasured. All images must have actual grids, visual tokens and feature rows accounted for before generation; each picture is capped at 280 visual tokens and total input at 8,192 tokens. These settings are a diagnostic budget, not native-detail overlay qualification.

This comparison reuses existing pinned runtime dependencies and does not install models on the user's machine. Publisher video/OCR capabilities motivate an experiment, but do not prove pristine-review performance. Raw frame hash matching, actual input/output counts, EOS and semantic validation are required. Processor differences and omitted audio prevent a claim of an isolated causal model advantage from a simple comparison.

Primary sources: [Qwen model card](https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct), [Transformers Qwen3-VL documentation](https://huggingface.co/docs/transformers/main/en/model_doc/qwen3_vl), [pinned image processor](https://github.com/huggingface/transformers/blob/v5.10.1/src/transformers/models/qwen2_vl/image_processing_qwen2_vl.py).

## Verification and current operation

`python3 -m unittest discover -s tests -p 'test_open_model*.py'`: **163 tests passed**. New tests exercise 60 windows with one metadata admission, challenge suppression, expiry and backward-clock behavior, typed preflight rejection, resume selection, deferred-failure measurement, Qwen feature budgets and explicit device placement. Source and prepared notebook wrappers parse under Python 3.11. These are software tests, not live model quality measurements.

Version 40 was dispatched to the same existing private notebook, after version 39 was terminal, fetched and verified. It uses the full 1,121-second source plan and both audit heads, a 6,300-second child deadline and a 7,200-second server cap. The frozen runner is `115e416d38123c7b5550996879bf49f2bbfdf31c916d8fc4dde9a86f2d66ceaa`. Its outcome is pending. No competing job or new notebook was started. Live quota was rechecked before dispatch; billing/paid scaling remains disabled.

The previously prepared CPU resume package was preserved at `release-review/open-model-review-20261010/queued-cpu-resume-after-38/package`, without dispatch. The Qwen package is at `release-review/open-model-review-20261010/qwen-challenger/package`, also undispatched. Submit neither until the active version is terminal and its outputs are fetched. Model/code changes must use a new attempt, and incompatible evidence must not fill coverage gaps.

```sh
kaggle kernels status naveeneppalapally/aerialviews-cpu-library-inspection
python3 scripts/inspect_open_model_pilot.py --attempt release-review/open-model-review-20261010/attempt-40
python3 scripts/evaluate_open_model_pilot.py --root release-review/open-model-review-20261010
```

The full goal remains incomplete. Open-model qualification on creator/footage-family-disjoint real references, dense transition and native overlay reinspection, independent audio checks, duplicate footage, complete boundary envelopes, post-trim duration and abrupt remote recovery remain release gates. No live catalog, APK or TV was changed.

Follow-up: [inspection island harvesting verification](open-model-island-harvest-verification-2026-10-11.md) adds conservative, evidence-bound thematic island nominations without changing the active version 40 runner. The lightweight suite now passes 172 tests. Live logs show progress beyond version 39's metadata admission failure, but final output and quality qualification are still pending.
