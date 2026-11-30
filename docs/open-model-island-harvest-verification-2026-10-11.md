# Open-model inspection island harvesting

Date: 11 October 2026. This is an implementation and local verification report, not a pristine-footage qualification or a completed Kaggle run.

## Problem and change

The whole-source ledger correctly accounts for every required head, but its source-wide theme intersection cannot describe separate thematic islands. A changing subject or defective middle window must not erase a promising interval elsewhere in the source. Conversely, joining ten-second shots, unknown audio, missing heads or model-reported absence into a pristine segment would be unjustified.

`curation/cloud/inspection_harvest.py` now derives inspection nominations from reparsed raw reports. It uses the pipeline's disjoint core timestamps and fixed sampled observation blocks. Exact co-primary theme sets stay on one interval. Changing sets split intervals; gaps, unresolved descriptions, nonexceptional aesthetic reports, missing heads, mismatched decoded inputs and unrefined defect/transition contexts prevent joining. Contexts use the existing eight-second inspection margin around leads, not a certified trim or an automatic content rejection.

Both required heads must reference the same actual decoded frame/audio hashes. Continuous audio must have its complete integer source clock and actual processed sample count. Generation must have EOS, actual input/output token measurements, matching token tensor dimensions, all 20 supplied image bounds, matching generation settings, exact candidate identity and metadata/decode hashes bound into the request. Estimated or missing usage does not qualify a nomination.

Nominal islands under 180 seconds are retained separately. A 300-second preference concerns nominal duration only. Every nomination explicitly states that post-trim minimum duration is unverified, bounds are not authoritative for playback, approval is false and all independent release gates remain required. Record, plan, policy and harvester source hashes identify the nomination. No catalog publisher consumes these outputs.

The evaluator now reports `sampled_inspection_nominations_not_approvals`. The frozen version 40 Kaggle runner, its request identity and its prepared resume compatibility were not changed. This analysis runs after receipt verification, without local inference or decoding.

## Verification

`python3 -m unittest discover -s tests -p 'test_open_model*.py'`: **172 tests passed** in 4.275 seconds. These are software tests, including generated and mocked fixtures. No model weights, decoder or GPU processes ran locally. `git diff --check` passed.

Nine new regressions cover multiple islands from one source, a channel introduction well beyond 30 seconds, changing primary themes, genuinely coexisting themes without duplicate intervals, ordinary versus exceptional model opinions, missing/different head inputs, actual generation accounting, nominal minimum duration, forged/synthetic responses and native-cut leads that cannot become automatic trims. Fixture labels are not a measured quality benchmark.

Version 39's already verified raw results were reanalysed locally. They still account for only 18 seconds in both heads, and yield **zero nominations, zero approvals and zero exceptional minutes delivered**. Its 63 temporal cores remain deferred because their aesthetic or required evidence does not support nomination. The raw Kaggle output and receipt are unchanged.

Version 40 remains active in the existing private Kaggle notebook. The latest captured live log records 12 valid experimental reports and reaches retrieval/review of `[108000,128000)` ms. This is an observation of live logs, not final receipt verification or a quality result. Completed output must be fetched and authenticated before preparing another dispatch.

## Remaining gates

Whole-source completion, independently qualified real visual/audio accuracy, native-detail overlays and effective quality, nonblack dissolves, complete exclusion envelopes, post-trim duration, shot-level duplicate evidence and abrupt remote checkpoint recovery remain unproven. The active run and existing prepared Qwen comparison do not certify these gates. No production catalog, APK, TV installation or unrelated Kaggle job was changed.

Follow-up: [dense reinspection implementation](open-model-dense-reinspection-verification-2026-10-11.md) connects sampled nominations and transition leads to resumable native-clock CPU measurements. It is prepared, not cloud-verified. The lightweight suite now passes 183 tests.
