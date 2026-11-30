# One MiniCPM Kaggle feasibility test: 2026-10-10

The authorized single test ran through the Kaggle CLI in the existing private
`naveeneppalapally/aerialviews-cpu-library-inspection` notebook, version 7.
Kaggle completed the notebook, but the model test failed before inference.
This is a failed setup experiment, not a footage quality benchmark.

## Observed result

- Hardware: two Tesla T4 GPUs, each reporting 15,636,037,632 bytes of memory.
- Runtime: Python 3.11.13, Torch 2.2.1+cu121, Transformers 4.51.0,
  AutoGPTQ 0.7.1 and Optimum 1.27.0.
- Model: `openbmb/MiniCPM-o-4_5-GPTQ`, exact revision
  `02b54c54c36f8b48e97501bb0fde5d178c62df38`.
- Dependency installation completed. The downloaded custom code matched all six
  reviewed hashes. Model loading then raised `ImportError`.
- The runner recorded only the exception class. Its exact failing import and
  message were not retained. Neither a specific dependency conflict nor model
  memory fit has been established.
- Setup and child execution took 214.77 seconds. Kaggle reported 0.0653075 GPU
  quota hours used after completion, approximately 3.92 minutes. The earlier
  quota reading was zero used; 29.9346925 hours remained with zero reserved.
  Paid scaling remained disabled. These are account quota observations, not
  inference GPU utilization measurements.
- No synthetic or real window reached inference. No quality, audio, watermark,
  theme, boundary, retrieval latency or inference speed result exists.
- Zero approvals, Gemini requests and production catalog writes. No second run
  was submitted. No local GPU inference or video decoding was performed.

## Integrity and local changes

All six files covered by the final notebook output receipt matched their
SHA-256 hashes after CLI retrieval. The inner runner receipt had one stale entry:
the outer notebook rewrote its own `setup.json` after the runner finished. The
final output receipt correctly covers that final version. This is not proof of
recovery from an abruptly terminated job.

The local runner now preserves exception classes, import module names and stack
locations without recording exception text, signed URLs or local variable values.
It checks AutoGPTQ and Optimum imports before downloading model weights. The
inner receipt now excludes files owned by the outer notebook. These corrections
are local and were not present in the submitted version 7.

Eleven lightweight offline regression tests pass, including wrong timestamp
coordinates, contradictory exceptional judgments, absent audio evidence and safe
exception diagnostics. Both Python modules and the submitted notebook compile.
Software checks provide no evidence of model accuracy or live media access.

## Remaining gate

Capture the actual import failure in a separately authorized bounded diagnostic
run before changing dependency versions or claiming a working replacement for
Gemini. After the model loads, finish the synthetic modality fixture and real
windows, then evaluate creator/footage-family-disjoint annotated footage. Short
sampled windows cannot certify 180-second continuous pristine intervals.

## Evidence

The preserved submission, before/after quota, installed package list, private
outputs, receipts and verification are under
`release-review/open-model-review-20261010/one-test/`.
The main machine-readable result is `result-verification.json`.
