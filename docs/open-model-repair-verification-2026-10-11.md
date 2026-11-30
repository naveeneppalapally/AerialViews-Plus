# Theme and fade repair verification

## Changes

The version 36 failure combined OTHER with CHANGING_OR_UNCERTAIN. The new
`TEMPORAL_VISUAL_V2_EXCLUSIVE_SUBJECT_STATE_FOUR_FIXED_BLOCKS` contract replaces
the independently generated theme list and consistency flag with one enum:
UNRESOLVED, OTHER, a named theme, or an explicitly enumerated co-primary theme
set. The pipeline maps that enum deterministically. It still validates candidate
identity, supplied coverage, timestamp coordinates, evidence and rationale.
UNRESOLVED remains uncertainty; it does not become a clean approval.

The old parser and raw responses remain unchanged. Request identities bind the
new prompt/schema, helper and runner hashes. Incompatible evidence cannot enter
the same parent ledger or reuse an exact inference cache. No schema version is
inferred from a response's shape.

Native FFmpeg scans now retain per-frame eight-bit YAVG measurements alongside
scdet threshold 10. Dark valleys are extended to nearby stable brightness
anchors or marked open when surrounding context is missing. This is conservative
inspection evidence: natural darkness, shadows and exposure changes are not
automatically editing defects. Nonblack dissolves can still escape this check.
Every brightness sample must match an observed native source PTS. Ledgers
rederive the leads from those measurements rather than trusting stored labels.

CPU nomination splits around those intervals, retains potentially clean islands
on either side, and stores unresolved brightness ranges for further inspection.
It never joins disconnected islands, blacklists the source or claims post-trim
approval. Negative detector results still require the rest of the audit.

HTTP 403, 429 and bot-challenge errors put the affected source into batch cooldown.
They remain retryable operational records. A failed native access probe also
prevents immediate repeated model-window retrieval for that source. Other
independent controls can continue without credentials or access bypass.

## Isolated verification plan

Version 37 is a bounded update to the existing private Kaggle notebook, not a new
notebook. The child is capped at 1,800 seconds; the server version at 2,700 seconds
including setup. Pre-dispatch free quota: 24.616920 of 30 hours unreserved,
zero reserved, paid scaling disabled. Reset response: 17 October 00:00:00,
timezone not supplied.

The trial compares FFmpeg scdet, brightness anchors and PySceneDetect Content 27,
Adaptive 3/min-content 15/window 2, and Threshold 12 on native timestamped
sequences. Detector minimum separation is one frame, not three/five minutes.
Its generated moving-texture control includes a known hard cut, black fade and
nonblack dissolve. A real 04:05-04:35 source interval surrounds the model's earlier
fade lead. Scdet uses native-resolution YUV; PySceneDetect uses scaled BGR from
the same decoded sequence. The comparison records that processing distinction.
Raw media and decoded pictures stay in bounded memory pipes, never output files.

The same reusable T4 model process reviews four toy subject controls plus real
windows at 00:20, 00:38, 03:38 and 04:14. The two previously invalid windows are
included; the other two are valid-response comparisons. Actual frame/audio
hashes must match the old inputs before any matched-input conclusion. These are
targeted twenty-second probes, not complete parent coverage or quality gold.

PySceneDetect 0.6.7.1 and OpenCV headless 4.11.0.86 are installed only inside the
Kaggle trial. Distribution metadata declares BSD-3-Clause and Apache 2.0
respectively. Production artifact/third-party eligibility remains a separate
check. Configuration follows the [pinned detector API documentation](https://www.scenedetect.com/docs/0.6.7/api/detectors.html);
distribution metadata: [PySceneDetect](https://pypi.org/project/scenedetect/0.6.7.1/),
[OpenCV headless](https://pypi.org/project/opencv-python-headless/4.11.0.86/).

## Local verification

All 142 lightweight regressions pass. New coverage includes legal co-primary
states, unresolved/changing subjects, rejection of mixed schema versions,
gradual fade anchors, open natural darkness, missing/invalid native samples,
detector frame-to-PTS mapping, retained islands, forged brightness evidence and
access cooldown. Historical receipts and the version 36 ledger revalidate.
No local model import/inference, media decoding, Android build, catalog
publication, Gemini request or spending ran.

Package, dispatch receipt and outputs:
`release-review/open-model-review-20261010/attempt-37/`.
Version 37 completed normally. Executed runner/helper/auxiliary identities and
all terminal output checksums were verified. All eight requests ended with EOS
and passed their versioned response validation. The four real frame/audio hashes
match version 36 exactly; both previously contradictory responses now validate.
The old raw reports remain intact and are not merged as equivalent new-contract
coverage.

The real native probe observed 719 frames. FFmpeg scdet again reported no cuts.
PySceneDetect Content emitted 256548/256590 ms, Adaptive 258383 ms and Threshold
257549 ms. These points sit within the transition; they are not safe playback
bounds. Brightness evidence yields an inspection envelope [255004,260177) ms
around dark core [256423,258675) ms, with context anchors on both sides. This
recovers the observed black-fade blind spot without treating its midpoint as a
complete exclusion.

The 480-frame control's known black fade spans 8000-12500 ms. Its brightness
anchors are 8041.667/12458.333 ms, each about one frame inside ground truth.
That measured contamination is why these anchors remain approximate leads,
requiring conservative margins and independent boundary refinement. All four
compared approaches missed the control's nonblack dissolve at 16000-18000 ms.
PySceneDetect therefore remains an isolated comparison dependency, rather than
a proven replacement for all transitions.

The controls expose semantic limitations despite valid responses: 5 of 16 toy
subject blocks match their expected theme sets, and 1 of 4 toy aesthetic grades
matches UNSUITABLE. These are diagrams, not real-footage precision or beauty
benchmarks. One real response labels wetlands and scattered trees as
FOREST+OCEAN_BEACH without describing marine scenery or substantial woodland.
The pipeline's whole-window intersection was already empty for that case, but
this is still insufficient supporting evidence.

A supplemental descriptive-support guard now retains those discrepancies as
visual reinspection leads and prevents unsupported labels sustaining a v2
parent's theme. Its new regression and local replay use the actual counterexample.
This guard was added after the cloud run; the frozen cloud outputs are unchanged.
It checks words against claimed themes, not visual truth. Matching keywords can
never independently qualify a theme, while missing support remains uncertain
rather than content rejection.

Measured wrapper runtime was 894.277 seconds, about 14.9 minutes. Median
inference was 43.053 seconds; median real-window retrieval/decode 28.345 seconds.
Actual model input/output tokens were 55872/1999 across eight requests. The trial
used 0.252992 account GPU hours, leaving 24.363928 unreserved; paid scaling is
still disabled. Allocation is not GPU utilization and the changed request scope
prevents a causal speedup claim.

Zero Gemini requests, approved segments, exceptional minutes or production writes
resulted. Remaining release gates include nonblack dissolves, independent real
theme/aesthetic qualification, native-detail overlays/quality, continuous audio,
complete exclusion envelopes with post-trim duration, duplicate footage and
remote abrupt-termination recovery. This repairs the observed structural response
failure and adds effective black-fade evidence; it does not qualify the complete
Gemini replacement.
