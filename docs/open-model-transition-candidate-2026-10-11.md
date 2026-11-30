# Pinned transition-model experiment and Qwen launcher correction

This prepares another isolated test. It does not adopt a new production dependency or certify any source. Current open-model results remain experimental with zero approved exceptional minutes.

## Why evaluate this detector

The measured generated dissolve was missed by FFmpeg threshold 10 and the three configured PySceneDetect detectors. The spatial blend experiment produced useful leads but cannot distinguish all coherent camera motion from editing. A detector trained on transitions is therefore a justified comparison candidate.

The [TransNet V2 publisher](https://github.com/soCzech/TransNetV2) reports F1 scores of 77.9 on ClipShots, 96.2 on BBC Planet Earth and 93.9 on RAI. These are publisher benchmark results, not our aerial footage results. [ClipShots](https://github.com/Tangshitao/ClipShots) includes manual gradual-transition annotations across diverse videos, and [PySceneDetect's benchmark tooling](https://github.com/Breakthrough/PySceneDetect/blob/main/benchmark/README.md) supports comparison on shared datasets. Dataset annotations and code licenses do not establish rights to deploy arbitrary source media or trained weights; production review remains separate.

## Prepared adapter

`curation/cloud/transnet_probe.py` imports only the standard library until its Kaggle-only model constructor runs. It loads the publisher's TensorFlow SavedModel rather than executing downloaded Python or loading an untrusted pickle. The three model files and repository license are pinned to commit `85cef72af9a916bdfd7cc94a670c9cdfbf12d1ed`, with exact sizes and SHA-256 checks from official Git LFS pointers. Only text code, license and pointer metadata were retrieved locally; model weights were not downloaded or executed locally. The repository [MIT license](https://github.com/soCzech/TransNetV2/blob/85cef72af9a916bdfd7cc94a670c9cdfbf12d1ed/LICENSE) is retained with the remote model artifacts. Production artifact qualification remains false.

The isolated CPU package adds `tensorflow-cpu==2.19.1` only when this experiment is explicitly enabled. It reuses the existing decoder and detector comparison on measured native frames. Analysis images use the upstream RGB 48x27 representation; this transform has no playback or geometry authority. Context windows contain 100 frames and retain disjoint central 50-frame predictions. Replicated edge frames supply model context only; output clocks cover every real input exactly once and never invent source coverage. Both probability heads and their native timestamp mappings are validated. Thresholded predictions are inspection hypotheses, not complete fade/dissolve envelopes or pristine approvals.

The next control renders one fixed quadratic spatial surface under continuous camera translation, with no edit operator. This tests misleading motion leads separately from the existing hard-cut/fade/dissolve control. It is generated on Kaggle, with only clocks, probabilities, summaries and hashes retained. No actual motion-control or pretrained-detector result has been measured yet.

Local attempt 46 is prepared, private and CPU only. Its dependencies, worker/helper/auxiliary identities, finite plan and wrapper are recorded. It remains undispatched while the Qwen comparison owns the existing notebook. Before dispatch, inspect the latest completed results and any source access cooldown; do not create a competing notebook or reset access failure history.

## Actual Qwen setup failure and correction

Attempt 44, server version 43, completed at the wrapper failure stage. Its authenticated outputs record `FileNotFoundError` for `source-admission-history.json`. The uploaded file was hash bound correctly, but the launcher's argument resolver only converted older plan/resume filenames to absolute paths. The relative history filename failed from the worker's different working directory. No weights loaded and no model response was generated. Account allocation increased by 0.0185422222 hours; this is not a utilization measurement or quality result.

The resolver now makes every declared auxiliary filename absolute. A regression executes only that assignment under an arbitrary worker root and checks the resulting path. It also rejects a modified source receipt. The corrected attempt 45 was accepted as server version 44, with unchanged Qwen model worker and request settings. At the last authoritative CLI check it was queued, not running inference. It carries the existing receipt-bound YouTube cooldown.

The lightweight suite passes 225 tests in 3.499 seconds. Additional checks cover native-clock probability completeness, missing/nonfinite/out-of-range outputs, open context edges, exact artifact/runtime identity, bounded context/tail padding, no local model import/execution and separate motion-control evidence. These tests prove software contracts, not real model accuracy. Native overlays, comprehensive audio, source-tail completion, disjoint real references, deduplication and abrupt remote recovery remain unqualified.
# Verified CPU control result: server version 46

The existing private notebook completed server version 46, local attempt 46, normally. All 16 downloaded files passed exact worker/helper/auxiliary hashes, full output receipts and semantic checks. The worker took 37.680 seconds and the wrapper 63.789 seconds. This CPU run added zero GPU allocation hours. TransNet's pinned TensorFlow CPU model and weights were actually loaded; setup took 12.751 seconds. The synthetic transition and motion controls took 12.106 and 10.100 seconds respectively.

All detectors saw the same 480 native frames at 24 FPS in a twenty-second generated control. Counts below are inspection leads intersecting known synthetic edits, not complete exclusion envelopes or real-footage accuracy.

| Detector | Hard cut leads | Fade leads | Nonblack dissolve leads | Leads outside known edits | Continuous-motion negative edit leads |
| --- | ---: | ---: | ---: | ---: | ---: |
| TransNet many-transition head | 1 | 2 | 1 | 0 | 0 |
| TransNet single-transition head | 1 | 0 | 0 | 0 | 0 |
| FFmpeg | 1 | 0 | 0 | 0 | 0 |
| PySceneDetect content | 1 | 2 | 0 | 0 | 0 |
| PySceneDetect adaptive | 1 | 2 | 0 | 0 | 0 |
| Threshold | 0 | 1 | 0 | 0 | 0 |
| Experimental blend | 0 | 19 | 6 | 0 | 22 |

The controls favor further TransNet evaluation and expose false leads from the experimental blend detector under continuous generated motion. They do not qualify either detector for production or verify clean three-minute intervals.

The real source's audio-tail metadata probe failed with `LOGIN_OR_BOT_CHALLENGE_EXIT_1` after 1.644 seconds. Shared admission state recorded the second access failure and blocked all three planned native reinspection windows without attempting each again. No actual audio-clock measurement, real transition result or quality rejection was produced. These windows remain pending.

Five complete metadata checkpoint files were captured from the private server log with no incomplete packet groups. This is normal-run metadata capture. Abrupt termination recovery and a new private Dataset checkpoint receipt remain unproven. Raw media was not persisted or published. Approved segments and unique exceptional minutes delivered remain zero.

