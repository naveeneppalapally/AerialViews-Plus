# First contiguous candidate review on Kaggle GPUs

Version 36 completed on the existing private `aerialviews-cpu-library-inspection`
notebook. Gemma E4B processed real pictures and continuous audio on two Tesla T4s.
This establishes a working GPU review path without Gemini. It does not establish
a reliable Gemini replacement or a pristine playback interval.

## Implemented workflow

CPU source screening produces nonapproved nominations. A receipt-bound plan
selects an inspection interval, divides it into overlapping twenty-second windows,
and assigns disjoint coverage cores. Each window receives separate defect/audio
and visual theme/aesthetic requests. One model process keeps its weights loaded;
decoding is reused across the two requests. Exact request identities, original
responses, measured input/output counts and native source-clock evidence persist
in experimental output. The ledger revalidates raw responses and keeps missing
heads pending. It has no approval or publication capability.

Optional resume packages require verified receipts and exact current decoded
frame/audio hashes before reusing completed inference. Configuration changes
invalidate reuse. Abrupt-termination remote persistence remains unverified;
completed Kaggle output recovery is the cloud behavior verified in this trial.

## Actual footage result

Source `3ao0MWDfOSM`, Saskatchewan Drone Footage Compilation (4K), was discovered
through its original creator's public page. The GPU review covered 00:20-05:20
of an 18:41 source. This is an inspection subset, not an approved segment.
Later footage remains outside this GPU review.

Of 34 scheduled tasks, 31 reached an end token and 29 passed semantic validation.
Two theme responses asserted OTHER while also declaring changing or uncertain
subjects. Validation retained both as failures, rather than repairing their
answers. Three stream requests returned HTTP 403 before inference. Other windows
of this source remained accessible; the source is not blacklisted. Access failures
remain separate from content findings and require cooldown, with no bypass.

The focused head accounts for 272 core seconds; the temporal head accounts for
254. Only 236 seconds have both valid heads. These durations exclude overlap and
do not imply a continuous clean interval.

All 14 valid aesthetic responses returned ORDINARY. These are model judgments,
not independently verified quality labels. A focused response describes a field
fading to a dark screen and then a train at sampled observations corresponding
to approximately 04:15-04:20. The native FFmpeg scdet threshold-10 scan produced
no cut leads there. This is a model-proposed inspection lead, not a measured full
fade envelope. The CPU nomination cannot be considered transition-free.

The probed analysis transport is 1280x676 with square pixels and BT.709 signaling.
Its aspect ratio is approximately 1.893:1, not 16:9. Aspect-preserving fit would
occupy about 93.9% of a 16:9 canvas. Analysis pictures were fitted to 960x508
without stretching. This transport does not verify native 4K detail, HDR or the
absence of small watermarks. Negative model checks at this resolution cannot
certify those properties.

## Local and cloud measurements

| Measurement | Result |
| --- | --- |
| Lightweight regression tests | 131 passed; no local inference or decoding |
| Wrapper elapsed time, including setup | 2,213.217 seconds, about 36.9 minutes |
| Model load | 55.198 seconds |
| Median inference per request | 44.551 seconds |
| Median successful fresh retrieval/decode | 26.928 seconds |
| Successful fresh window decodes | 16; 15 subsequent requests reused decoding |
| Actual model input/output tokens | 216,990 / 8,512 across 31 requests |
| Maximum allocated VRAM, cards 0 / 1 | 11,427,678,208 / 14,163,244,544 bytes |
| Lifetime peak process RSS | 23,184,007,168 bytes |
| Kaggle account allocation delta | 0.620253 hours; not measured GPU utilization |
| Remaining unreserved weekly allowance | 24.616920 of 30 hours; paid scaling disabled |
| Gemini/API consumption | Zero Gemini requests |
| Unique exceptional minutes approved | Zero |

Token counts include both heads and context overlap, not unique delivered
footage. First approval time, theme precision, false rejection and boundary
contamination remain unmeasured. No creator/footage-family-disjoint annotated
reference set or matched Gemini comparison exists. These numbers are local
software checks and one live cloud trial, not estimated performance gains.

## Next experiment and release gates

The next trial should address the observed weaknesses before scaling discovery:

1. Use a versioned theme contract that represents a resolved theme set or an
   unresolved subject state without contradictory fields. Compare the two failed
   inputs under the new contract; retain the original responses unchanged.
2. Reinspect the fade at native timestamps. Compare inexpensive FFmpeg evidence
   with short-cut PySceneDetect Content/Adaptive configurations and dedicated
   fade evidence. Measure complete exclusion envelopes and detector cost.
3. Continue CPU screening of pending source ranges and other original creators.
   Prioritize new promising candidates rather than repeating this ordinary
   five-minute trial. No conclusion about useful later footage follows here.
4. Qualify native-detail overlays, continuous speech detection, selected original
   frame mappings and duplicate footage on independent real references. Recheck
   each proposed island's duration after justified inward trimming.

Publication also requires complete compatible audit coverage, durable remote
interruption recovery, verified workload/model eligibility, and the existing
single-writer catalog checks. No APK, production catalog or unrelated job changed
in this experiment.

Frozen package, receipts, raw responses and detailed conclusion are in
`release-review/open-model-review-20261010/attempt-36/`. The command below verifies
and reevaluates downloaded terminal output without executing model inference:

```sh
python3 scripts/inspect_open_model_pilot.py --attempt release-review/open-model-review-20261010/attempt-36
python3 scripts/evaluate_open_model_pilot.py --root release-review/open-model-review-20261010
```

Download and verify terminal output before pushing another version: the installed
Kaggle client ignores the version qualifier for output downloads, so exact package
and request hashes bind these receipts to the executed version.
