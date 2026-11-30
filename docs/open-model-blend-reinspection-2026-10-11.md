# Nonblack transition experiment and recovery correction

This is an implemented, prepared experiment. The updated detector has not yet run on cloud footage. It does not certify a dissolve, a complete exclusion envelope or pristine content.

## Reason for the experiment

The authenticated version 37 transition comparison missed the generated nonblack dissolve at 16-18 seconds with FFmpeg scdet and the three tested PySceneDetect detectors. A dark-frame fade detector cannot resolve that particular blind spot. Increasing detector minimum scene length to three minutes would hide short edits rather than solve it.

`curation/cloud/transition_probe.py` now adds an independent spatial blend fit alongside the existing detectors. It derives ephemeral cell means from the same decoded frames at approximately 250 ms intervals. Fits span one, two or four seconds and require spatially varying endpoint changes, multiple intermediate mixture levels, small fit residuals and bounded monotonic progress. These are experimental thresholds, not calibrated accuracy thresholds.

Only clocks, feature hashes, aggregate fit metrics and ambiguous leads are retained. No pixels, cell vectors, MP4s or frame images are saved. Native-frame timestamps remain authoritative. The actual feature geometry, executed settings and feature clocks are validated. Brightness-only changes and abrupt jumps are tested separately from mixtures.

Camera motion can produce the same signal. Moving, nonlinear, low-contrast and small-area dissolves can be missed. Consequently the output kind explicitly says `LINEAR_BLEND_OR_COHERENT_MOTION_AMBIGUOUS`. It cannot authorize rejection, trimming, thematic approval or publication. Negative results cannot prove absence of transitions. Native FFmpeg and PySceneDetect coverage still inspect short edits independently.

## Prepared measurement

The existing private CPU refinement package now includes `--transition-control`. Before its real-source windows, this optional stage decodes the existing generated 20-second signal on Kaggle. It separately counts each detector's leads intersecting the known hard cut, fade and nonblack dissolve, plus leads outside all known edit intervals. This exposes both missed edits and unrelated leads. Counts are rederived from the output evidence; they are synthetic measurements, never real quality precision or complete boundary coverage.

The finite real-source plan remains the actual version 37 context `[247004,268177)` ms, split into overlapping bounded windows. The CPU package uses the same existing notebook, no GPU model and no Gemini requests. It remains undispatched while version 40 is active. After whole-source results are verified, dispatch must recheck terminal notebook status and free-account quota.

## Recovery correction

CPU refinement package normalization previously copied window records but omitted `source-transport-state.json`. Direct worker resumption tests did not expose that packaging gap. A new regression passes actual mocked outputs through the real package preparer and verifies that source-level failure counts and cooldowns survive receipt normalization. A new window identity therefore cannot reset failed source admissions across batches. A transport-state file alone is insufficient to prepare a resumable batch.

The lightweight suite passes 190 tests. Seven added tests cover linear mixtures, hard cuts, static and brightness-only changes, nonlinear spatial changes, insufficient sampling, reversing motion, the unavoidable motion ambiguity, invalid clocks/features and evidence authority, and rederived synthetic detector counts. Existing cloud-resume tests now also cover the package normalization path. These are small mathematical signals and mocked transport evidence, not decoded local media or model quality benchmarks.

The active version 40 runner, shared helper, source session and nomination reviewer retain their exact dispatched hashes. No cloud restart, competing job, new notebook, local model/decode, production catalog write, APK build or deployment occurred. Pristine approvals remain zero. Native-detail watermark inspection, independent audio qualification, full boundary refinement, real reference evaluation and remote abrupt-termination recovery remain pending.
