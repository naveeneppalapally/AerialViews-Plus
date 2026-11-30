# Extensive Kaggle open-model tests

## Theme/fade repair, version 37 (complete and receipt-verified)

The same private notebook completed an eight-request targeted Gemma v2 trial on
two T4s. All eight responses validated, including the two former contradictory
real reports. All four real frame/audio hashes match version 36. Native brightness
evidence recovered the fade around 04:15-04:20 that scdet missed; detector event
points were not promoted to playback bounds. The run cost 0.252992 account GPU
hours, with 24.363928 unreserved hours remaining.

This also exposed continuing limitations: all compared detectors missed the
nonblack dissolve control; only 5/16 toy theme blocks and 1/4 toy aesthetic grades
matched their known expectations. Unsupported wetland/ocean/forest labels now
receive descriptive-support reinspection leads and cannot sustain a parent theme.
All 142 lightweight tests pass. Zero new approvals or production writes.
See [the repair implementation and full measured results](open-model-repair-verification-2026-10-11.md).

## Real nomination review, version 36 (complete and receipt-verified)

On 11 October the user authorized the proposed GPU experiment. Version 36
completed normally on the same existing private notebook, with two actual T4s.
The new receipt-bound nomination intake, overlapping task planner, exact cache
identity and raw-response revalidating ledger inspected source `3ao0MWDfOSM`
from 00:20 to 05:20. Its 17 twenty-second windows each received defect/audio and
visual theme/aesthetic requests. No synthetic controls were scheduled.

Of 34 tasks, 31 completed generation and 29 validated. Two theme responses
contradicted their own uncertainty fields; three transport requests returned 403.
Valid core coverage is 272 seconds for defects/audio, 254 for themes/aesthetics,
and 236 with both heads. Missing coverage remains pending and the source is not
blacklisted. All 14 valid aesthetic responses returned ORDINARY. A model-described
fade near 04:15-04:20 was not detected by FFmpeg scdet threshold 10; it requires
independent boundary inspection. No interval is approved.

The run consumed 0.620253 account GPU hours, leaving 24.616920 unreserved hours
with paid scaling disabled. Wrapper runtime was 2,213.217 seconds; median model
inference was 44.551 seconds. Output file sets/checksums, executed runner/helper/
plan hashes and the rederived ledger were verified after download. All 131
lightweight tests pass, including the two actual invalid responses and resource
accounting that excludes cached historical counters. No local model inference,
media decoding, Android build or production write ran.

Optional exact-cache resume is implemented but cloud interruption recovery is
not yet verified. Native-detail overlays, independent continuous audio, selected
original-frame mappings, complete exclusion envelopes, post-trim duration,
duplicates and independent real reference qualification remain release gates.
See [the full result and next experiment](open-model-real-candidate-results-2026-10-11.md).
Frozen evidence: `release-review/open-model-review-20261010/attempt-36/`.

This continues the historical [version 7 test](open-model-kaggle-test-2026-10-10.md)
after the user authorized repeated tests. The target remains the existing private
`naveeneppalapally/aerialviews-cpu-library-inspection` notebook. All inference and
media decoding run on Kaggle; local work is limited to CLI calls, metadata,
receipt verification and small standard-library tests.

## Scope and acceptance

The first acceptance gate is a usable audiovisual reviewer: the model must load,
receive actual images and continuous audio, finish generation and return evidence
that validates against exact candidate identity and source offsets. This is
separate from proving a replacement for Gemini or approving a screensaver segment.
Twenty-second sampled windows cannot satisfy the 180-second viewing policy.

No Gemini calls, key grants, billable services, production catalog writes, APK
installation or changes to unrelated Kaggle jobs are part of these experiments.
No raw media or decoded frame files are persisted. YouTube transport is resolved
with metadata-only yt-dlp; FFmpeg reads the selected streams into bounded memory
pipes on Kaggle. The model receives images/audio, not a YouTube watch URL.

## Failures retained, then repaired

| Notebook version | Observed result | Resulting change |
| --- | --- | --- |
| 7 | Model load ImportError, incomplete diagnostic | Import preflight and redacted stack evidence before weight download |
| 8 | AutoGPTQ import reached datasets/PyArrow and failed | Pin compatible PyArrow, datasets, NumPy and related binary packages |
| 9 | GPTQ block pattern did not match nested language model | Preserve packed weight layout and set nested block path on the checkpoint config |
| 10 | Constructor rejected init_vision argument | Put modality flags on the config object |
| 11 | Model loaded and reviewed six controls plus one real YouTube window; one of seven reports validated | Replace model timestamp arithmetic with explicit observation indices |
| 12 | Eight completed inferences; four reports validated, including both real YouTube windows | Remove example answer that the model copied; constrain JSON generation |
| 13 | Nine inferences; seven reports validated under that version's contract. Two real windows reached the 1,024-token cap without an end token | Bound response descriptions, use one beam, preserve partial responses and require complete observation evidence |
| 14 | Seven controls completed and validated with 20 image/audio bounds each; all three real windows hit login/bot challenges before decoding | Separate access failures; test evidence-first classification and a public audiovisual reference |
| 15 | Ten completed inferences. All seven controls had correct speech enums; all three real reports failed semantic validation | Separate aesthetic grading from typed defect presence and pipeline suitability; constrain ordered inspection leads |
| 16 | Ten completed inferences; zero valid reports. All declared partial sample coverage; one response contained a raw tab inside a JSON string | Clarify sample review versus native coverage, constrain prose characters, explicitly define each finding as a defect check |
| 17 | Nine valid sampled reports; correct speech on seven controls, but zero of five target visual defect kinds detected. One source transport returned 403; wrapper hit deadline during finalization | Specific defect labels, description before classification, simpler measured grammar and per-window decoder budgets |
| 18 | Nine model attempts hit the grammar budget; no finished responses. Measurements show 20-22 seconds of token filtering in 47-54 calls. Patagonia again returned 403 | Replace regex decoder states with bounded string states and an explicit alphabet; defer repeatedly forbidden transport |
| 19 | Nine finished responses, eight valid reports, correct speech on seven controls; zero correctly typed visual-defect controls. Quoted title evidence rejected by final prose regex, with incorrect title timing also present | Align escaped-quote validation and test independent required feature checks without aesthetic grading |
| 20 | Seven finished control responses, four valid reports. Correct large/small watermark and border checks, but false cuts in all four valid static controls. Three responses declared partial supplied coverage. Both YouTube windows unavailable | Clarify coverage and observed evidence; retain native-frame detector PTS and test injected features on a public real reference |
| 21 | Seven finished control responses, one valid report. Six declared partial coverage; late-title response also reversed its indices. NASA file accessible but lacked an audio track | Preserve failures and switch to an isolated Gemma E4B challenger rather than relaxing validation |
| 22 | Gemma stopped before weight download: the enforcer imported a tokenizer base class from an obsolete Transformers path | Alias the same public class at that legacy import path; reject conflicting exports |
| 23 | Gemma loader returned, then result serialization failed on Transformers 5 diagnostic sets; log reported disk offload | Preserve diagnostic sets as JSON arrays and record placement before GPU-only admission; adjust bounded per-card placement allowance |
| 24 | Complete Gemma weight load and GPU-only placement, 20 image markers and continuous audio received. All seven requests exhausted GPU 1 memory during prefill | Redistribute early layers explicitly while keeping shared-KV producers/consumers together; defer remaining controls after an OOM |
| 25 | Explicit layout loaded, but every request failed when per-layer projection and token embeddings were added across different GPUs | Keep both per-layer embedding components together; extend the placement invariant and reuse tokenizer constraint data |
| 26 | Seven completed, valid Gemma control responses; 33 of 35 required feature presences correct. Missed borders and hallucinated visible intro text from spoken words | Keep independent geometry/temporal checks; test real scenery and known injected visual features without fabricating source audio |
| 27 | Eleven completed reports validated under that version's contract. Repeat controls scored 33/35; real-scenery logo/title detected, borders missed, transition answers inconsistent. Missing-audio prose implied listening | Enforce a factual unavailable-audio description as well as UNCERTAIN; test themes/aesthetics separately and compare an audio-withheld control |
| 28 | First thematic control finished and validated; second exhausted GPU 1 memory. Twelve remaining requests deferred without retrieval or inference | Move audio tower/projection to GPU 0; release window tensors and record memory after cleanup, retaining the same inspection coverage |
| 29 | Fourteen completed inferences, thirteen reports valid under that version's contract; both YouTube windows decoded, including minute 61. No OOM, but substantive classification/description errors remain | Retain memory layout; enforce measured digital-zero audio as a pipeline fact and keep broad model judgments out of automatic approvals |
| 30 | Four targeted audio-fact requests completed and validated, including real YouTube footage beyond hour one. Digital silence, actual speech and missing audio stayed separate | Retain the measured-fact guard; full thematic/quality reliability and 180+ second approval remain unproven |
| 31 | Sixteen completed temporal inferences, fourteen valid; two other windows failed source-clock parsing. Only five of nine required real subdivisions accounted for | Preserve incomplete parent coverage; correct clock formatting and constrain escaped prose without repairing old responses |
| 32 | CPU-only source probe completed with zero GPU allocation delta; both clock regressions still failed. New creator source measured 127 seconds, below the product minimum | Compare scene event tags with their attached integer frame PTS; defer short sources before GPU admission |
| 33 | Both integer-clock regressions passed, 600 native frames each; all four generation attempts hit the grammar budget | Keep clock correction; abandon expensive regex generation path and constrain decoded generation vocabulary instead |
| 34 | CPU batch verified; five native scans cover 14:56 of a new source and nominate one 14:55.708 threshold-defined gap; later ranges remain pending | Send nominations to further inspection, never treat detector absence as pristine proof |
| 35 | All four targeted responses completed with EOS and validated; grammar processing stayed at 1.892-4.311 seconds | Retain bounded-string decoder and generation-only ASCII vocabulary; full content accuracy remains unqualified |
| 36 | Real five-minute nomination: 29 of 34 tasks valid, two contradictory themes, three 403 failures. All 14 valid aesthetic grades ORDINARY; one model-described fade missed by native scdet | Retain failures and ordinary judgments; refine theme contract and fade evidence before another candidate. Zero approvals |
| 37 | Versioned theme state: 8/8 valid, all four real inputs match v36. Native brightness recovers real black fade; nonblack dissolve control still missed. Semantic control errors retained | Keep typed uncertainty, descriptive-support reinspection and boundary gates. Do not adopt point detectors or model grades as pristine proof |

Version 11 control names exposed their expected features, so it is debugging
evidence rather than a blinded accuracy test. Versions 12 onward use opaque
fixture IDs. In version 12 four rejected JSON responses ended with an extra
period. Its otherwise valid reports frequently copied UNCERTAIN/OTHER values
from the prompt example. Schema validity alone did not establish useful judgment.

Version 12 did recognize large text, a late subscribe title, alternating colors,
speech, a tone and electronic music in descriptions. It missed the black bands
in the letterbox fixture. These are qualitative observations from synthetic
controls, not real-footage precision figures.

Version 13 fixed JSON formatting but did not provide reliable classification.
All six controls returned UNCERTAIN speech, including the spoken introduction
and actual digital silence: zero of six speech enums matched their control.
It described a large logo and late subscribe title, missed letterboxing and
mislocalized alternating color changes. The successful 720-740 second real
window described coast and instrumental music but supplied evidence for only
observations 0-6. Version 14's complete-coverage contract would reject that
report. Historical validation counts retain their original acceptance contract.

The first Norway window and a Patagonia window at 3,660-3,680 seconds both
decoded actual images and audio in version 13, then exhausted generation.
Those are retryable operational failures, not unsuitable sources. Median
inference time was 102.959 seconds, child runtime 1,529.103 seconds, and the
account allocation delta was 0.4787564 hours. Account quota used after that run
was 1.1286731 of 30 hours, with zero reserved and paid scaling disabled.

Version 14 recognized both the large and low-contrast 12-pixel corner logo and
localized the late subscribe title to observations 10-19. It described alternating
colors but did not provide precise cut times. It again missed letterboxing; the
independent pixel profile measured exactly 80 black rows at each edge in all 20
letterbox observations. These pixel checks remained leads, not quality verdicts.

Only one of seven speech enums matched its known control. The spoken introduction
was described correctly but labeled UNCERTAIN, and digital-zero input was often
described as faint background noise. The revised system instructions alone did
not repair these contradictions. Seven schema-valid reports are not seven
correct audiovisual judgments. All generated sequences reached an end token;
the median inference was 32.625 seconds, peak allocated VRAM 10.309 GiB and peak
reserved 10.396 GiB. This is a measured run, not a causal speedup benchmark.
Quota used after version 14 was 1.2386817 hours, a 0.1100086-hour allocation delta.
The YouTube failure category was LOGIN_OR_BOT_CHALLENGE; no cookies, proxies,
identity rotation or bypass were used. None of those sources was content-rejected.

Version 15's seven speech enums matched their controls, and all ten inferences
reached an end token. All three YouTube windows retrieved actual images and
continuous audio, including 3,660-3,680 seconds in the Patagonia source. That
report described a persistent "Scenic Relaxation 4K" watermark, two different
landscapes and piano music, but called the interval EXCEPTIONAL despite defects
and uncertainty. The first Norway report put "no logos detected" into issues,
then called it EXCEPTIONAL. The later Norway report produced reversed 7-to-2
observation indices. All three failed validation; no guesses or repairs made
them approvals.

Version 15 median inference was 35.119 seconds across ten inputs; median
retrieval/decode was 26.208 seconds across its three YouTube inputs. Peak
allocated/reserved VRAM was 10.309/10.396 GiB; lifetime peak process RSS was
5.905 GiB. Child runtime was 536.997 seconds and account allocation delta
0.2055272 hours, bringing usage to 1.4442089 of 30 hours. The Commons reference
failed with captured HTTP 429 before video decoding and remains in cooldown.
Changing its seek strategy did not establish a working public-reference path.

## Runtime and source evidence established through version 12

- Pinned model: `openbmb/MiniCPM-o-4_5-GPTQ`, revision
  `02b54c54c36f8b48e97501bb0fde5d178c62df38`.
- All six custom-code hashes checked before execution; version 12 additionally
  had no missing, unexpected, mismatched or error weight-loading entries.
- Two assigned Tesla T4 cards, each reporting 15,636,037,632 bytes. The model
  runs on GPU 0; two assigned cards are not assumed to form one memory space.
- Version 12 peak allocated VRAM across eight inferences: 11.267 GiB; peak
  reserved: 12.473 GiB. Median inference: 52.710 seconds per 20-second input.
  Actual input embedding lengths were 2,410 to 2,448 tokens. Output counts and
  generation end-token status are retained per request.
- Real source `rI9x6DvOaao` was retrieved and reviewed at 30-50 seconds and
  720-740 seconds. Actual duration was 1,614 seconds and creator ID was
  `UClbu-Pv_A3YP73mjL1WgxKw`. No aesthetic reference label is supplied.
- Selected transport was 720p, fitted to 960x540 without padding or stretching.
  Resampled timestamps in the source clock covered each window at 1 FPS;
  original frame timestamps before resampling were not retained, so this is not
  an exact-boundary test. Continuous 16 kHz mono
  audio had 320,000 samples and checked start/end PTS. This does not establish
  native 4K compression quality or absence of tiny/intermittent overlays.
- A Commons audiovisual control failed during stream decoding and remains an
  operational retryable failure, not unsuitable content or a rejected source.
- Account quota used through version 12: 0.6499167 of 30 hours, zero reserved,
  paid scaling disabled. Quota delta is account allocation consumption, not
  measured GPU utilization or an extrapolated collection throughput.

## Current refinements and repeat test

Version 13 tested constrained JSON decoding with pinned, MIT-licensed
[LM Format Enforcer](https://github.com/noamgat/lm-format-enforcer/tree/v0.11.3).
The schema owns exact candidate ID, required evidence, enums and observation
indices. Independent semantic validation still rejects out-of-order indices,
contradictory exceptional judgments, empty evidence and incomplete responses.
The model's actual end-token IDs are also used by the format constraint.
Version 15 ran on the same existing notebook. It generated visual/audio
observations before speech and judgment, using the library's documented required
field order constraint. The speech result is measured only on seven synthetic
controls, not a creator-disjoint real audio benchmark. It added a bounded, nonseeking decode of the public
[Quadcopter audiovisual reference](https://commons.wikimedia.org/wiki/File:Quadcopter_(drone).webm)
and retains both the reference attribution and the original YouTube reference
identity. Public reference testing does not establish reliable YouTube access.

Version 16 is submitted to the same notebook with a different, explicit contract:
the model reports whole-subdivision visual/audio summaries, declares whether it
assessed all supplied observations, and grades aesthetic beauty separately from
typed findings. Each finding identifies a defect kind, PRESENT/ABSENT/UNCERTAIN
presence and ordered approximate observation indices. The pipeline derives final
suitability: present defects or speech are UNSUITABLE; unresolved checks/audio
are UNCERTAIN. A beautiful watermarked image is not eligible, and a typed negative
check is not a defect. OTHER cannot coexist with a sustained named theme.

Summary bounds are supplied by the pipeline for the requested subdivision, not
inferred from a model's event timestamps. Actual processed input counts must
still be 20 images and 20 audio bounds, the independently checked source mapping
must match, and partial model coverage is rejected. A coverage declaration and
window-wide summary are not proof of full-motion/frame-by-frame inspection.
This contract differs from versions 14-15's union of evidence-event intervals;
historical validation counts must not be presented as the same acceptance test.
The 180-second product policy and independent dense/native inspection gates are
unchanged. Every experimental result remains nonpublishable.

Version 16 leaves the 429 reference in cooldown and reuses source metadata/stream
addresses only in memory for at most three minutes within the batch. A source
access failure defers its other window in that batch, without permanently
blacklisting the source or its clean islands.

Version 16 completed ten image/audio inferences, all with end tokens, but none
passed strict validation. Nine responses were parseable JSON and all declared
PARTIAL_OR_UNCERTAIN coverage. One response contained an unescaped tab in a JSON
string and was rejected without repair. Several positive observations, such as
clear scenery and professional-looking camerawork, were incorrectly returned as
PRESENT defects. No evidence was promoted to an approval. Median inference was
40.388 seconds; child runtime was 579.142 seconds. The account allocation delta
was 0.2240731 hours, bringing usage to 1.6682819 of 30 hours, with zero reserved
and paid scaling disabled.

Version 17 clarifies that coverage concerns reviewing the supplied 20 images and
audio chunks, while unsampled/native coverage remains a separate pipeline gate.
It explicitly defines defect findings, requests short factual sentences, and uses
a bounded printable-prose regex in the JSON grammar. This follows the pinned
[enforcer's string-pattern implementation](https://github.com/noamgat/lm-format-enforcer/blob/v0.11.3/lmformatenforcer/jsonschemaparser.py).
Strict JSON and semantic validation remain in place; invalid reports are never
sanitized into usable evidence.

Version 17 completed nine inferences, all with end tokens and 20 image/audio
bounds. Seven controls and both Norway windows validated. Speech enums matched
all seven controls, but none of five injected visual defect types was correctly
identified in typed findings. General synthetic scenery or camerawork was often
classified as a PROVENANCE defect; this does not establish detection of a logo,
introduction, cut or black bar. Both real windows received UNSUITABLE judgments
from such broad findings. No real-footage false-rejection rate can be calculated
without independent labels.

The first Norway inference took 635.195 seconds, the later one 148.746 seconds;
median inference across nine inputs was 121.068 seconds. Peak allocated/reserved
VRAM was 10.309/10.396 GiB and lifetime peak RSS 5.262 GiB. The Patagonia transport
returned HTTP 403 and remains retryable, with no content rejection or bypass.
The runner recorded TRIAL_COMPLETED at 1,796.349 seconds, but the outer wrapper
hit its 1,800-second child deadline during finalization and recorded
SETUP_OR_DEADLINE_FAILURE. Both states are preserved; this is not a clean batch
completion. Final wrapper receipts and exact runner identity verified. Account
allocation delta was 0.5380472 hours, for 2.2063292 of 30 hours used, zero reserved
and paid scaling disabled.

Version 18 removes twenty duplicated object branches from the
findings grammar. Finite observation-index enums remain in the schema, and the
independent semantic validator still rejects reversed intervals. Token-filter
calls now measure cumulative and maximum grammar time, so a later cloud run can
separate this overhead from total inference latency. It was submitted to the
same existing notebook. Its decoding projection also removes length-counting regex
states, while the authoritative final schema validator retains character/length
limits and rejects oversized responses. Both schema and decoding-grammar hashes
are recorded separately in request identity. Generation remains capped at 1,024
tokens and requires an end token. The next decoder checks a 120-second window
budget between steps and a 20-second cumulative grammar budget after callbacks;
these checks cannot interrupt an individual stalled callback or GPU kernel. The
30-minute child-process limit remains the hard outer bound. Its results must not be inferred from version
17's partial log.

Version 18 narrows finding kinds to actual visual/audio defects, removes model
guesses about source provenance and puts each observed description before its
kind and presence. Source provenance stays in pipeline metadata and remains a
publication gate. Synthetic or non-nature content is graded separately, leaving
findings for the specific overlays, transitions, speech, geometry or pixel damage.

Version 18 finished normally at the wrapper level, with no valid reports or
finished responses. Nine attempts received 20 image/audio bounds and measured
2,776-2,815 input embedding tokens, then stopped with
WINDOW_GRAMMAR_BUDGET_EXCEEDED_RETRYABLE. Cumulative grammar time was
20.050-21.603 seconds in 47-54 callbacks; maximum callback time was
1.639-1.977 seconds. These are measurements of token filtering, not generated-token
usage or aesthetic quality. The proposed regex projection did not solve the
decoder cost. The per-window budget prevented a repeat of version 17's long
inference. Patagonia returned HTTP 403 again and was not audited or content-rejected.
Child runtime was 411.279 seconds, outer runtime 611.693 seconds and quota delta
0.1764633 hours, bringing account use to 2.3827925 of 30 hours, with zero reserved
and paid scaling disabled.

Version 19 completed on the same existing notebook. It uses the library's
bounded string parser with an explicit prose alphabet instead of regex states.
The final schema still enforces its original prose pattern, lengths, exact
identity, enums, coverage and semantic consistency. Both schema and decoding
configuration remain in request identity. The repeatedly forbidden Patagonia
window is deferred with a receipt-bound cooldown record, not blacklisted; its
previous successful beyond-hour-one decodes remain historical evidence. Version
19 completed nine responses with end tokens, eight of which validated. All seven
speech enums matched their controls, including the invalid late-title response's
raw speech field. None of the five visual-defect controls had an accepted correct
typed finding. Large and small logos, alternating colors and black bars were
often described but classified as VISUAL_ARTIFACT. The small logo was placed in
the wrong corner. The late-title response used legitimate escaped quotation
marks rejected by the final prose pattern, and incorrectly localized its title
to observations 0-10 rather than 10-19. Fixing the quote contract does not fix its
temporal error.

Both real Norway windows validated. The later window declared edits absent,
contradicting earlier trials' cut descriptions at the same bounds. There is no
independent dense cut annotation to resolve that inconsistency, so its optimistic
judgment cannot become an approval. Median inference was 35.832 seconds, child
runtime 459.611 seconds, outer runtime 524.735 seconds and model load 18.949
seconds. The account allocation delta was 0.1501728 hours, bringing use to
2.5329653 of 30 hours, zero reserved and paid scaling disabled. All output receipts
and the executed runner hash verified; wrapper finalization completed normally.

Version 20 is a focused diagnostic, not a complete audiovisual audit. Five
independent required checks replace the model-selected findings list: watermark,
title/intro, editing transition, geometry and speech. Every check requires observed
evidence, presence and approximate observation indices. It does not ask for
aesthetic or thematic classification. Clean diagnostic results therefore remain
UNCERTAIN and nonpublishable, with omitted full-audit gates recorded explicitly.
The evaluator excludes compatibility theme placeholders from theme measurements
and measures false alarms as well as injected-defect detection. The generation
and final schema both allow escaped quotes while rejecting control characters;
invalid responses are never repaired or sanitized.

Version 20 completed seven control inferences with end tokens; four reports
validated. It correctly typed the large logo, small logo and black borders with
0-19 ranges. All four valid reports falsely declared edits in static images.
Across their 20 required checks, 15 presences matched the synthetic controls,
four were false alarms and one was uncertain. Three responses declared partial
supplied coverage and failed validation. The raw late-title response located its
title at 10-19 correctly, but an invalid response is not accepted evidence. The
speech control also hallucinated visual branding and borders. This is not a
reliable complete reviewer. Median inference was 25.945 seconds, child runtime
271.464 seconds and outer runtime 325.182 seconds. Quota delta was 0.0951253 hours,
for 2.6280906 of 30 used, zero reserved and paid scaling disabled.

The first Norway metadata request returned LOGIN_OR_BOT_CHALLENGE. The second
window was deferred within the same batch rather than retrying or bypassing it.
This is not a content rejection. Final receipts and executed runner hash verified.

Version 21 is submitted to the same notebook. It explicitly distinguishes
missing supplied observations from uncertain feature checks, and asks for actual
evidence rather than copied definitions. It removes the solid-color-cut example
that several version 20 responses copied into static controls. It also retains
native decoded frame PTS and FFmpeg scdet leads before 1 FPS model sampling,
without the output frame cap that could prematurely terminate the native scan.
The source-clock parser rejects missing, reversed, out-of-range or mismapped
event timestamps. Neither a point detector nor a sampled model certifies a
complete transition exclusion envelope.

The challenged Norway and forbidden Patagonia sources are deferred explicitly.
Version 21 attempts an official [NASA ISS reference](https://svs.gsfc.nasa.gov/30623/)
and three known overlays on copies of its real decoded images in cloud memory.
The [official API](https://svs.gsfc.nasa.gov/api/30623/) identifies the 720p stream
and source revision; [NASA SVS usage guidance](https://svs.gsfc.nasa.gov/help/)
states public-domain status unless noted and warns of some licensed audio.
This trial does not publish media or approvals. It verifies source audio exists
before decoding; absent audio is not filled with silence. The unmodified source
has no gold cleanliness or quality label, so the evaluator scores injected
positive features only, not unknown negative checks. Native scene leads refer
to the unmodified base. No raw media or frames are saved. A single RAM window
cache with a 180-second expiry bounds repeated decoding.

Version 21 completed seven control inferences with end tokens, but only the large
logo report validated. It correctly observed that logo and the absence of edits,
yet labeled a uniform image with no borders as a PRESENT geometry defect. Six
responses declared partial supplied coverage. The late-title response additionally
gave reversed 10-to-2 indices. Several responses copied definitions instead of
observations; spoken words were hallucinated as visible text. Median inference
was 29.251 seconds, child runtime 294.083 seconds and outer runtime 514.329
seconds. The quota delta was 0.1479756 hours, bringing account use to 2.7760661
of 30 hours, zero reserved and paid scaling disabled. Final receipts and runner
identity verified and wrapper finalization completed normally.

The NASA metadata and ffprobe request succeeded, but the actual file had no
audio stream. The adapter recorded REFERENCE_AUDIO_UNAVAILABLE_NOT_PROOF_OF_SILENCE
and deferred its dependent contextual probes. It did not fabricate an audio
track or infer the audio of the related YouTube upload. Native scene detection
therefore remains prepared code with parser regression tests, not a completed
real-footage boundary measurement. Public-reference access does not prove
YouTube transport reliability.

Version 22 is submitted to the same existing notebook with an isolated
[Gemma E4B](https://huggingface.co/google/gemma-4-E4B-it) runtime, revision
`ee0ef6023621cff504d758262d4e04895a5af4a2`. The public metadata declares Apache-2.0
and ungated access; the probed LICENSE filename returned HTTPError, so this
is a publisher declaration rather than a fetched artifact license file.
No weights are downloaded locally. Transformers 5.10.1 and Torch 2.8.0 use a
separate environment without MiniCPM's GPTQ stack. Config SHA-256 is checked,
remote custom code is disabled, loading diagnostics must be empty and layers
must fit on the two actual GPUs with a 12 GiB placement budget per card. CPU
or disk model offload is rejected; this is explicit layer placement, not pooled
T4 memory. Hardware fit remains an experiment until the cloud result exists.

The challenger receives the same seven blinded control images and actual audio
samples. Its processor uses one continuous 20-second audio segment instead of
MiniCPM's interleaved chunks. Image/audio start markers, actual input/output token
counts, generation end token and per-device peak memory are recorded. The raw
audio must contain 320,000 finite samples; a wrong modality count or oversized
input fails. Both runner and shared-helper identities are checked when outputs
are fetched. The contract remains a focused diagnostic without themes or beauty
grading. Different processor/runtime settings prevent a causal throughput claim.
Version 22 failed import preflight before downloading weights or running any
inference. LM Format Enforcer 0.11.3 imports PreTrainedTokenizerBase from
transformers.tokenization_utils, where Transformers 5 no longer exports it.
The library's outer error said Transformers was not installed; the captured
caused ImportError identifies the actual incompatible import. Child runtime was
12.047 seconds and outer runtime 67.496 seconds. Quota delta was 0.0229622 hours,
for 2.7990283 of 30 used. Executed runner/helper identities and final output
receipts verified. No model quality or fit result can be inferred from this run.

Version 23 retries the same challenger with a narrow compatibility alias from
the public Transformers PreTrainedTokenizerBase export to the enforcer's legacy
module path. It preserves the identical class, does not rewrite tokenization,
and refuses to overwrite a conflicting class. Both behavior and idempotence have
regression tests. Version 23 passed that import preflight and downloaded the
pinned model. The loader returned, but the result writer could not serialize
Transformers 5 diagnostic sets. The log also reported disk offload; inference
never started. No complete weight validation or GPU fit is claimed. Child
runtime was 150.926 seconds, outer runtime 214.256 seconds and quota delta
0.0643069 hours, for 2.8633353 of 30 used. Runner/helper identities and final
receipts verified.

Version 24 serializes diagnostic sets deterministically without discarding their
contents; any missing/unexpected/mismatched keys or conversion error still fails.
It saves the actual placement map before rejecting CPU/disk model offload, and
tests a 13 GiB per-card placement budget on the same actual T4 hardware. This
slightly larger budget is a fit experiment, not a claim that memory is pooled.
Version 24 verified empty loading diagnostics and GPU-only layer placement, but
all seven requests ran out of GPU 1 memory during the initial forward pass before
any output token. The first input had 6,764 actual tokens, 20 image start markers,
one continuous audio marker and 320,000 samples. The captured allocation failure
requested another 1.37 GiB while that card had about 431 MiB free, 13.74 GiB
allocated by Torch and 14.56 GiB total physical memory. The map put just layers
0-3 on GPU 0 and most language layers on GPU 1. Empty diagnostics and a loaded
model therefore did not establish inference fit. Child runtime was 243.953
seconds, outer runtime 307.383 seconds and quota delta 0.0907414 hours, for
2.9540767 of 30 used. Runner/helper identities and output receipts verified.

Version 25 uses an explicit layout: early layers 0-21 on GPU 0, layers 22-41
on GPU 1. This follows the pinned Transformers implementation's sharing rules:
the last non-shared sliding/full-attention producers (22/23) and consumers
(24-41) stay together because shared_kv_states are excluded from automatic
tensor movement. Tied input/output embeddings stay together. Planned and actual
maps are saved; loaded weights must remain below 13 GiB on each device. This
is a measured-failure-driven fit attempt, not a memory or speed improvement
claim. An OOM records attempted latency and per-card peaks, then defers remaining
controls under a retryable operational state. It never rejects source content.
Version 25 loaded successfully, but seven requests failed at the per-layer
embedding addition in project_per_layer_inputs: its projection was on GPU 0 and
token-identity embedding on GPU 1. The first failed attempt took 5.335 seconds,
with allocated peaks of 6.940/9.559 GiB on GPUs 0/1. Those earlier failure peaks
do not establish that a completed forward pass fits. No output token was
generated. Child runtime was 231.421 seconds, outer runtime 422.375 seconds and
quota delta 0.1217008 hours, for 3.0757775 of 30 used. Output receipts and
runner/helper identities verified.

Version 26 colocates per-layer projection, projection norm and token-identity
embeddings on GPU 1, preserving the native arithmetic rather than changing
model behavior. The placement test covers that invariant. It also reuses
tokenizer constraint data across controls, records processor duration/tensor
shapes and explicitly describes the continuous audio timeline in the prompt.
The source implementation is pinned at
[Transformers 5.10.1](https://github.com/huggingface/transformers/blob/v5.10.1/src/transformers/models/gemma4/modeling_gemma4.py).
Version 26 completed all seven controls with end tokens and valid reports. Of
35 required feature-presence checks, 33 matched their synthetic reference, with
one miss and one false alarm. Large and small logos were detected throughout
0-19; the late visible title was localized to 10-19. The cut fixture was detected
but only its first change was localized (1-2), despite repeated changes. The
letterbox fixture was incorrectly reported free of borders, while independent
pixel measurements found 80 black rows at both edges in every observation.
The spoken introduction was detected, but also hallucinated as visible intro
text and localized to observation 0 only. Those intervals cannot be used as
verified exclusion envelopes. All seven speech presence enums were correct;
this does not establish speech endpoint accuracy or natural-audio performance.

Median inference was 46.130 seconds per 20-second control; child runtime was
460.533 seconds and outer runtime 719.071 seconds. Peak allocated memory was
9.797/13.510 GiB on GPUs 0/1, with maximum reserved memory 11.117/14.176 GiB.
This completed forward pass establishes fit for the exact tested processor and
generation settings, with tight headroom on GPU 1. It does not establish fit
at higher FPS/resolution or longer inputs. Quota allocation delta was 0.2055117
hours, bringing use to 3.2812892 of 30 hours, zero reserved and paid scaling off.
Executed runner/helper hashes and all output receipts verified. No exceptional
minutes or production approvals resulted.

Version 27 is submitted to the same notebook. It repeats the blinded controls
and adds an unmodified 20-second NASA video-only window plus three known injected
visual features on its real scenery. Source audio absence is recorded explicitly;
the processor receives no audio marker, sample or fabricated silence for these
four requests. Only SPEECH is constrained to UNCERTAIN, independently of visual
checks, and semantic validation rejects speech presence/absence without audio.
Coverage concerns supplied images only; every result remains nonpublishable.
The native-frame detector runs before 1 FPS sampling, preserving absolute source
PTS. A single RAM window with a 300-second expiry bounds repeated decoding.
Only injected positive features have reference labels; unknown source negatives,
theme/aesthetic accuracy and audio remain unscored.

Version 27 completed eleven inferences with end tokens and reports valid under
its original contract. The seven repeat controls again had 33 of 35 correct
feature presences, the same border miss and visible-title false alarm. On real
scenery the injected logo was detected over 0-19, and the late title over 10-19.
The injected 80-row top/bottom bands were missed again; pixel measurements found
them in all 20 observations. Unknown base-source negatives are not scored.

The unmodified NASA window decoded 500 native frames at 25 FPS, retaining PTS
30,000 through 49,960 ms, with a maximum 40 ms gap. FFmpeg scdet produced leads
at 35,800, 47,280 and 47,320 ms. These points are not verified cut/dissolve
exclusion envelopes. Gemma reported no transitions on the unmodified base and
late-title copy, but transitions on the logo and border copies, despite identical
underlying source frames. Sampled temporal judgment cannot be the sole gate.

The actual source probe found 1280x720 with pixel aspect 9:8, giving display
aspect 2:1. The existing deterministic geometry policy therefore reports
OTHER_ASPECT; preserving this composition in a 16:9 fit occupies 8/9 of the
canvas. This is a geometry measurement, not an aesthetic rejection or permission
to crop. The sampling adapter preserved that aspect in 960x480 square pixels.

All four video-only replies used UNCERTAIN speech, yet their descriptions said
"No audible speech detected" or implied supplied audio. The original presence
validator accepted those descriptions. They fail the strengthened current
unavailable-audio contract: missing audio must be described exactly as
"No audio supplied; audio unassessed." This is a pipeline fact, not forced
model perception. The evaluator retains historical validation and separately
flags this mismatch; outputs are not repaired or promoted.

Median inference was 43.611 seconds, child runtime 644.213 seconds and outer
runtime 710.353 seconds. Quota delta was 0.2018661 hours, for 3.4831553 of 30
used, zero reserved and paid scaling disabled. Executed runner/helper identities
and final output receipts verified. The new native measurement covers only
the supplied 20 seconds, not the complete source or a 180-second candidate.

Version 28 is submitted to the same existing notebook with `--contract thematic`.
It uses the prior typed-findings contract for whole-sample visual/audio summaries,
sustained primary/co-primary themes, specific findings and aesthetic rationale.
The initial four-theme taxonomy remains in this experimental contract; additional
catalog categories are not measured here. It repeats the seven controls, real
NASA window and three injected visual features. A further control retains the
speech fixture's exact images while withholding audio, keeping speech unassessed
and testing false visible-title claims. These synthetic controls have no real
beauty label. Two other legacy YouTube sources are attempted at 60-80 seconds
and 3,660-3,680 seconds, subject to measured duration and actual transport.
A bot challenge or rate limit defers the remaining YouTube probe in the batch;
previously challenged/forbidden sources remain deferred. Metadata titles and
legacy labels are never sent as visual proof. Missing audio descriptions are
schema constrained and independently semantically validated. No report can
publish an approval.

Version 28's first thematic control completed and validated in 41.400 seconds,
with 7,098 measured input tokens and 217 output tokens ending in EOS. Its flat
synthetic screen was aesthetically UNSUITABLE with OTHER theme and speech ABSENT.
It described the corner logo but typed it TITLE_INTRO rather than WATERMARK;
the broad findings head is not a substitute for independent required checks.
The second request failed during prefill after 8.409 seconds: GPU 1 needed
386 MiB with about 243 MiB free, while the error reported 13.49 GiB allocated and
714.71 MiB reserved but unallocated. This does not independently establish a
memory leak or fragmentation as the sole cause. Twelve remaining cases were
deferred, including all NASA and YouTube probes; they were not content-rejected
and provide no new access measurement. Child runtime was 188.013 seconds and
outer runtime 246.193 seconds. Quota delta was 0.0732028 hours, for 3.5563581 of
30 used, zero reserved and paid scaling off. Receipts, runner/helper identities
and selected contract verified.

Version 29 moves the audio tower and projection to GPU 0, retaining the
shared-KV and per-layer embedding invariants on GPU 1. The native model explicitly
moves audio features to the input-embedding device before insertion; no forward
arithmetic is patched. It also releases per-window tensors, collects unreachable
objects and releases unused allocator cache, preserving model weights. Memory
before/after cleanup and loaded-weight allocation are recorded. The
[pinned PyTorch memory documentation](https://docs.pytorch.org/docs/2.8/notes/cuda.html#cuda-memory-management)
distinguishes allocated tensors from reserved cache; releasing cache cannot make
live tensor memory disappear. No allocator option, CPU offload, FPS, resolution,
model precision or audio sample reduction is used in this retry. The revised
placement is a fit experiment until the full repeated cloud batch completes.
Version 29 completed fourteen inferences with EOS; thirteen reports validated
under that version's contract. All eight flat synthetic controls received
UNSUITABLE aesthetic grades, including the audio-withheld control, which made
no positive title/logo claim. These are hard-negative synthetic results, not
real aesthetic precision. Missing-audio descriptions now satisfy the exact
fact contract on the NASA and withheld-audio requests. The broad findings head
still mislabels a logo as TITLE_INTRO, repeated edits as VISUAL_ARTIFACT, and
misses the injected border. On real scenery the late title ends at observation
16 in its report despite being injected through 19. Model bounds remain leads.

Both new YouTube sources delivered actual sampled video and continuous audio.
`5MtaQzFseho` at 60-80 seconds came from Epic Destinations, measured duration
415 seconds and highest reported height 2160. Its report described changing
daytime fjord/mountain and nighttime aurora scenes, but returned OCEAN_BEACH,
SNOW_MOUNTAINS and OTHER together. It was rejected rather than repaired or
treated as sustained co-primary subjects. Native scdet had a lead at 76,200 ms.
This does not claim the rest of that source is unsuitable.

`EColTNIbOko` at 3,660-3,680 seconds came from Aerial Earth, measured duration
38,781 seconds and highest reported height 2160. The selected transport was
720p, with 16:9 display aspect and BT.709 transfer. All supplied audio samples
were digitally zero, all 20 sampled images had no measured border lead, and
the native scan had no threshold-10 cut lead within this window. This is not
proof of complete-source cleanness or pristine 4K quality. The model reported
snowy mountain scenery and SNOW_MOUNTAINS, despite the discovery title saying
forests; no independent theme label is available. It graded ORDINARY, fabricated
natural sounds in its summary, and called the analysis format 960x540 a PRESENT
GEOMETRY defect. That is not evidence of distortion or bars. The schema-valid
report therefore remains unsuitable as an authoritative content rejection or
approval. No whole-video blacklist or catalog write resulted.

Median inference was 41.228 seconds; child runtime 792.108 seconds and outer
runtime 1,056.934 seconds. Maximum allocated memory was 10.741/13.287 GiB on
GPUs 0/1; maximum reserved 11.996/13.699 GiB. After each tensor/cache cleanup,
allocated memory returned to the same 6.036/8.772 GiB on those devices across
all fourteen requests. This establishes repeated inference fit for these exact
settings, not longer/higher-resolution requests. Quota allocation delta was
0.2987142 hours, for 3.8550722 of 30 used, zero reserved and paid scaling off.
Runner/helper identities, selected contract and output receipts verified.

The next package is `attempt-30/package`. It adds a
guard for independently measured digital-zero input: the response must record
speech ABSENT and the exact fact "Supplied audio samples are digitally zero;
no speech." It still supplies the actual track, preserves missing audio as a
different state, records that the fact belongs to the pipeline, and excludes
that forced enum from model speech-accuracy metrics. Semantic regression tests
reject invented natural sounds/music against this fact. Version 30 is submitted
to the same notebook with `--verification-subset`: synthetic silence, actual
speech, missing audio and the real hour-one reference. It retains the actual
track and image settings, testing only the changed audio-fact path and its
counterexamples. Version 29 did not run this guard.

Version 30 completed all four requests with EOS and valid reports. The silent
fixture and actual minute-61 YouTube window returned the exact digital-zero
fact, owned by the pipeline. The nonzero spoken-intro control remained model
classified SPEECH PRESENT; missing audio remained UNCERTAIN with the exact
unavailable-audio description. No silence fact was scored as successful model
speech classification. On the real window the geometry check was ABSENT and
themes were SNOW_MOUNTAINS plus FOREST, whereas version 29 returned a geometry
false claim and only SNOW_MOUNTAINS. This single changed response is not proof
of a general geometry or theme fix; the speech fixture still mislabeled its
solid-color image as a geometry defect. Broad judgments remain unqualified.

Median inference was 38.704 seconds, child runtime 324.329 seconds and outer
runtime 603.698 seconds. Quota allocation delta was 0.1729444 hours, for
4.0280167 of 30 used, zero reserved and paid scaling disabled. About 25.972
unreserved hours remain in the last verified snapshot. Executed runner/helper
identities, selected contract, case profile and output receipts verified. The
existing notebook finished normally. No raw footage/frame files, Gemini calls,
approved segments, catalog writes or Android deployments resulted.

The measured outcome is a working cloud audiovisual model process and useful
specific probes, not a proven full Gemini replacement. The next evaluation
should separate required defect checks from a narrower thematic/aesthetic head,
represent changing themes over time, corroborate native boundaries and inspect
complete 180+ second candidates. Native 4K overlay/quality review and a
creator/footage-family-disjoint annotated reference set remain necessary before
claiming reliable approval precision. Repeating generic broad prompts on these
same small controls does not close those gates.

## Temporal visual head and three-minute coverage trial

Version 31 completed on the existing notebook from `attempt-31/package`.
It uses `--backend gemma --contract temporal`, retaining the pinned model,
FP16 placement, twenty 1 FPS pictures and actual continuous audio input per
twenty-second request. The new head judges visual subjects and aesthetics only;
it makes no hearing or defect claim. Four required five-picture blocks each
describe their own subjects before assigning themes. Bare mountains do not
satisfy SNOW_MOUNTAINS without visible snow/ice, and incidental trees do not
satisfy FOREST. Changing/unresolved subjects within a block require an empty
theme list. The pipeline computes intersections across blocks, preserving
changing sets and allowing multiple genuinely coexisting subjects. It owns
the block-to-source timestamp map; the model cannot set playback bounds.

Eight blinded toy controls test forest, ocean, snowy versus bare mountains,
coexisting forest/mountains, changing forest/ocean, incidental trees and a
flat screen. They are generated drawings and known-subject contract probes,
not natural footage, real theme precision or exceptional aesthetic references.
No fixture name, title, creator or expected label is sent to the model.

The trial also retains the twenty-second changing-scenery Norway reference,
then covers `EColTNIbOko` at 61:00-64:00 in nine adjoining twenty-second
subdivisions. A manifest fixes the parent and required subdivision IDs before
requests. The parent ledger reparses each raw result, checks completion, source,
model/runtime/settings identity, native source-clock evidence and exact partition.
Missing/invalid subdivisions keep it pending. A separate bounded 180-second
native-frame scan observes the seams without resetting the scene detector at
each subdivision. Detector points remain inspection leads; they are not verified
dissolve/title exclusion envelopes. Complete sampled visual coverage alone never
becomes an audiovisual approval, even with exceptional model aesthetic grades.

The package was prepared after 105 lightweight contract/evaluation tests passed.
No local inference or media decoding ran. Before dispatch, Kaggle reported
4.0280167 of 30 hours used, zero reserved, paid scaling disabled and reset
`2026-10-17T00:00:00` without a supplied timezone. The 45-minute server cap and
30-minute child cap remain unchanged. Executed runner/helper identities and output
receipts subsequently verified against the frozen package.

Sixteen actual requests finished with end tokens; fourteen passed the temporal
contract. On the toy drawings, 22 of 32 block theme sets matched their expected
sets and six of eight whole-window intersections matched, including one result
whose changing blocks were unresolved rather than correctly classified. Only
two of eight drawings were graded UNSUITABLE. These toy outcomes do not establish
natural-footage aesthetic accuracy or a false-rejection rate. The Norway report
repeated a daytime coastal description across all four blocks, despite earlier
reports of changing scenery and a native scene lead at 76.2 seconds. This is a
possible missed change requiring independent reference labels, not evidence that
the narrower head fixed temporal judgment.

The real three-minute parent remains pending: five of nine required subdivisions
validated, accounting for only 100 of 180 seconds. Two subdivisions failed native
timestamp parsing. Two model responses contained escaped newline characters in
descriptions/rationale and failed the printable-prose rule. They did not fail
because of contradictory theme arrays, and were not sanitized into valid reports.
The independent continuous scan measured 5,394 native frames from 3,660,020 to
3,839,970 ms, a maximum 40 ms gap, and nine threshold-10 scene leads. Those leads
are not verified exclusion envelopes, but do not justify a pristine three-minute
claim. Median inference was 49.333 seconds, child runtime 1,320.348 seconds and
outer runtime 1,382.183 seconds. The account allocation delta was 0.3891372 hours,
bringing usage to 4.4171539 of 30 hours, zero reserved and paid scaling disabled.

Version 32 used `attempt-32/package`, `--backend cpu`. It requested
no GPU and installs only the already pinned yt-dlp, EJS and Deno metadata runtime,
without Torch, Transformers or model weights. It screens the original-creator
[Alaska sunset lead](https://alaskanomad.com/alaska-sunset-continuous-drone-shot/)
whose YouTube oEmbed reports `6nQSJLP6bUo`, title "Alaska Sunset: Continuous Drone
Shot" and author Alaska Nomad. The creator describes a continuous flight without
narration; those statements are discovery signals, not measured quality or cuts.
The cloud metadata measured a 127-second source with a maximum reported height
of 2,160 pixels and selected 720p analysis transport. Its title/creator claims
remain discovery evidence, not clean-footage proof. No lead is an approved URL.

The CPU runner first records actual metadata and a complete source work plan.
Each native scan is at most 180 seconds, overlapping adjacent scans by one second
so scene-detector resets do not hide the seam. It enforces source-clock frame
ordering and reports unresolved gaps. The finite batch admits at most eight
windows and stops admission after seven minutes, with individual scan deadlines.
Unexamined/failed windows remain pending. Only measured contiguous components
nominate nominal gaps of at least 180 seconds; disconnected components are never
joined. Fractional source timestamps round inward before this nominal duration
filter. These gaps have no verified trim margin or fade/title exclusion envelope,
and require the full visual/audio/native-quality audit and post-trim minimum.
The CPU runner saves no raw videos or frames and publishes no catalog.

The CPU pass completed normally in 57.237 outer seconds with no visible NVIDIA
devices, no heavy model imports and no GPU account allocation delta. Its source
scan measured 3,793 native frames, a maximum 34 ms gap and no threshold-10 cut
leads. The last frame was at 126,526 ms, leaving 474 ms of unresolved coverage
against the rounded 127-second metadata duration. The coverage validator retained
that uncertainty. Regardless of this gap, the source is below the 180-second
minimum and produced no long-gap nomination. Future passes defer it before GPU
admission without turning this into a whole-video content blacklist.

Both fixed minute-61 clock probes still failed in version 32. Integer frame PTS
were retained, but scene event tags still used the old one-millisecond comparison
against rounded debug times. FFmpeg's
[timestamp formatter](https://github.com/FFmpeg/FFmpeg/blob/n4.4.2/libavutil/timestamp.h)
uses six significant digits, and its
[scene detector](https://github.com/FFmpeg/FFmpeg/blob/n4.4.2/libavfilter/vf_scdet.c)
prints the event time through that formatter from the attached frame PTS. At
hour-one offsets this can round by several milliseconds. The corrected parser
uses explicit integer microsecond ticks as authority and accepts a printed event
tag only when it matches the exact attached-frame time or its expected formatter
representation. Source bounds remain strict; rounded tags never own cut bounds.
Offline tests include a valid rounded tag and a nearby incorrect tag.

Version 33 targets these two clock failures before loading weights. If either
probe fails, GPU inference is deferred. Its four requests include two toy controls
and the two real subdivisions whose prose contained escaped newlines. The temporal
decoder retains the schema's printable-ASCII regex, preventing control-character
escapes during generation. Historical invalid responses remain invalid. Request
identity includes this changed grammar and its hash. The full
parent manifest remains intact, with seven other subdivisions deliberately
unscheduled in this format probe; even four successes cannot complete that parent.
The package was prepared after 117 lightweight tests passed, with no local model
inference or media decoding.

Version 33 completed and its exact runner/helper and output receipts verified.
Both fixed clock windows measured 600 native frames. Printed frame times rounded
by up to 5 ms; the attached-frame event tags rounded by up to 1.133 and 4.2 ms.
The authoritative integer ticks remained inside their supplied source intervals.
All four model attempts stopped with WINDOW_GRAMMAR_BUDGET_EXCEEDED_RETRYABLE:
80-81 token-filter calls consumed 21.506-22.420 seconds before the callback limit
could fire. There were zero finished responses and zero usable reports. The
20-second budget was not raised. Child runtime was 412.383 seconds, outer runtime
563.253 seconds and account allocation delta 0.1624819 hours, bringing usage to
4.5796358 of 30 hours. Paid scaling remained disabled.

Version 35 uses the enforcer's documented
[decoded regular-token vocabulary](https://github.com/noamgat/lm-format-enforcer/blob/v0.11.3/lmformatenforcer/tokenenforcer.py)
to build a generation-only ASCII vocabulary with no backslash or control tokens.
It retains the bounded-string decoder's cached path instead of regex traversal.
EOS is handled separately, the input tokenizer/media are unchanged, and the
original strict response schema still rejects oversized or invalid prose. A
hashed exclusion policy is part of every exact request identity. This prevents
generating escaped newlines rather than rewriting old responses. Its cloud
performance and runtime compatibility were subsequently measured on the targeted
run. The latest 121 lightweight tests include split/combined escape tokens,
Unicode/control tokens, source vocabulary preservation and final length rejection.
They also prevent combining incompatible generation vocabularies or processing
settings across subdivisions, and reject sparse 1 FPS samples masquerading as
dense native-frame coverage. The full suite passed in 0.207 seconds; no local
model or media processing ran.

Version 35 completed normally, and its executed runner/helper, selected contract,
case profile and output receipts verified. All four requests finished with EOS
and valid reports: two toy controls and the two real minute-61 subdivisions that
previously emitted escaped newlines. The generation vocabulary retained 149,716
of 262,120 decoded regular tokens. No completed response was rewritten. All four
cases match version 33 on actual frame/audio hashes, prompt/schema hashes, model
revision, FPS, resolution and generation settings; the changed decoder vocabulary
and grammar remain explicit differences. `attempt-35/matched-regression-inputs.json`
retains these comparisons. Cumulative grammar time was 1.892-4.311 seconds across
266-303 callbacks, versus budget failures at 21.506-22.420 seconds in version 33.
This demonstrates the tested format/budget correction, not a footage-quality or
exceptional-minute throughput gain.

The two toy theme probes matched their expected block themes, but both drawings
were graded ORDINARY rather than UNSUITABLE. One real description and rationale
end mid-phrase at the prose-length bound. The JSON response completed; useful,
well-written aesthetic reasoning is still not established by schema validation.
The two real reports named coexisting forest/snow subjects; one graded ORDINARY,
the other EXCEPTIONAL without independent quality labels. Neither result is an
approval. The parent ledger accounts for only 40 of 180 sampled visual seconds;
seven required subdivisions remain unscheduled/pending, and native scans retain
two scene leads inside the examined parts. No evidence from different processing
identities was merged to fill those gaps.

Median inference was 45.431 seconds, child runtime 422.218 seconds and outer
runtime 640.000 seconds. The account allocation delta was 0.1831911 hours, bringing
usage to 4.7628269 of 30 hours, zero reserved and paid scaling disabled. About
25.237 unreserved hours remain in this verified snapshot. All media/model work
ran on Kaggle. No new notebook, Gemini request, raw footage/frame file, production
catalog write or Android deployment resulted. Approved exceptional minutes remain
zero, and the notebook is COMPLETE.

The next CPU package, `attempt-34/package`, adds two original-creator leads:
Joshua Zorn's [Saskatchewan footage](https://www.saskatchewanweather.ca/post/18-minutes-of-4k-drone-footage)
and Alaska Nomad's [extended Cook Inlet film](https://alaskanomad.com/west-cook-inlet-extremely-extended-version-long-slow-for-extra-scenery-mount-redoubt-chisik/).
Creator descriptions of uncut shots/barely edited footage only prioritize metadata
and native scans. They are not annotations of pristine quality. Each source now
has its own hashed manifest file, plus an aggregate manifest, so another creator's
work plan cannot overwrite it. The entire batch shares an eight-source-scan admission
limit and a 420-second admission deadline; a scan already admitted can run for
up to 150 seconds. Two fixed twenty-second clock probes run separately before
these source scans. Metadata has separate 90-second deadlines, and the wrapper's
1,800-second child cap is the hard batch bound. Unexamined tails remain pending.
The suite passed 118 lightweight tests before this CPU package was prepared,
including distinct-source manifest isolation. Version 34 was subsequently
submitted after version 33 output verification and completed with verified exact
runner/helper identity and output receipts. It took 495.869 child seconds and
503.010 outer seconds, with no GPU allocation delta or model import. Five native
scans covered [0,896000) ms of the Saskatchewan source; each measured 4,315-4,316
frames. Scan latency ranged from 76.206 to 105.375 seconds. The detector recorded
one threshold-10 lead at 292 ms and no subsequent leads in that examined range.
It nominated [292,896000) ms, 895.708 seconds, for further inspection. This is a
detector-defined candidate, not proof of no low-contrast edits, dissolves, titles,
speech or watermarks. No boundary envelope/margin or exceptional quality was
verified. The selected analysis transport remains 720p; source metadata reported
a maximum height of 2,026 pixels, not independently verified native 4K quality.

The Saskatchewan metadata duration is 1,121 seconds; two tail windows remain
pending. The extended Alaska source measured 1,749 seconds, maximum reported
height 2,160, and retained all ten work-plan windows pending after the admission
deadline. The 127-second Alaska source was deferred before scan/GPU admission.
None was content-blacklisted, none approved, and there is no claim about useful
footage in unexamined ranges. GPU usage remained 4.5796358 of 30 hours with paid
scaling off. Version 35 was submitted only after fetching these completed outputs.

CPU dispatch does
not require available GPU hours, and cannot request paid GPU scaling. This pass
does not claim interrupted-container recovery from its atomic local writes.

Version 14 also measures black edge bands and actual digital-zero
audio independently of the model. Dark borders are inspection leads, not proof
of letterboxing: dark scenery can resemble bars. A low-contrast 12-pixel corner
logo is an additional difficult control. Input-level FFmpeg duration limits
prevent the audio decoder from reading the remainder of a long source after
trimming. A selected legacy source is tested beyond hour one; its legacy labels
are not visual evidence or an approval.

Request identity includes the exact candidate, pinned model, prompt/schema
hashes, decoded image/audio hashes, runtime/runner hashes, processing mode, FPS,
resolution, audio representation and generation settings. No cache is promoted
to an approval. Per-window records are atomic and final outputs have SHA-256
receipts. Interrupted-job recovery and external checkpoint receipts are not yet
demonstrated by a completed notebook output.

## Operating the prepared workflow

The scripts never execute or install on import. The runner rejects local heavy
execution and CPU inference fallback. Each cloud child has a 30-minute limit;
the notebook has a 45-minute server runtime cap. CLI dispatch checks current
free quota, paid scaling and the existing notebook's state, and records intent
before the network mutation. It refuses an active notebook or duplicate attempt.

```sh
python3 scripts/prepare_open_model_pilot.py --output release-review/open-model-review-20261010/attempt-NN/package --dependency-cache release-review/open-model-review-20261010/attempt-14/package/dependency-artifacts.json
python3 scripts/dispatch_open_model_pilot.py --package release-review/open-model-review-20261010/attempt-NN/package
python3 scripts/inspect_open_model_pilot.py --attempt release-review/open-model-review-20261010/attempt-NN
python3 scripts/evaluate_open_model_pilot.py --root release-review/open-model-review-20261010
```

Use `--backend gemma` when preparing the isolated challenger. Add
`--contract thematic` for its separate sampled themes/aesthetic/evidence trial.
Use `--contract temporal` for the narrower four-block visual head and the
fixed three-minute reference coverage trial.
Use `--backend cpu` for secret-free native source screening with no model
installation or GPU request.
The default remains
the historical MiniCPM runtime; preparation never dispatches or installs locally.

Use a fresh attempt directory for each authorized run. Fetch completed outputs
before another push. The installed Kaggle SDK ignores version suffixes for
status/output requests, so the inspector verifies executed runner SHA-256 rather
than trusting a version-qualified slug. Never print or embed credential files.
Inference needs no Gemini/Kaggle secret inside this notebook; the local CLI uses
its existing authentication.

## Remaining production gates

The observed Torch 2.2.1 GPTQ runtime works in this experiment but is below the
[publisher's currently documented Torch 2.3 minimum](https://huggingface.co/openbmb/MiniCPM-o-4_5-GPTQ). A supported, licensed runtime
must be evaluated before production adoption. Preserve this measured version
instead of silently upgrading an ABI-sensitive quantization environment.

No creator/footage-family-disjoint gold set of exceptional, ordinary, unsuitable
and ambiguous real footage exists for this trial. Theme precision, false
rejection, boundary contamination and comparative exceptional-minute throughput
remain unmeasured. Full-source dense cut/dissolve/title inspection, native overlay
checks, complete 180+ second coverage, duplicate footage review, interrupted-run
recovery, workload/delivery eligibility and controlled catalog integration remain
release gates. No URLs or model-reported scores are counted as approved minutes.

## Evidence

`release-review/open-model-review-20261010/attempt-*/` retains prepared payloads,
submission receipts, quota snapshots, exact cloud outputs and verification.
`extensive-test-results.json` summarizes completed, receipt-verified attempts,
separating synthetic controls from live windows and leaving unsupported accuracy
metrics null. The latest lightweight suite passed 121 contract/evaluation tests.
The
control evaluator checks the actual injected defect independently of overall
aesthetic grades, including late-title observation indices. These
software tests do not certify pristine footage.

The evaluator compares exact decoded frame/audio and schema hashes for
versions 20 versus 26, 21 versus 27 and 26 versus 27. All seven control media
hashes and check schemas match in these pairs. Prompt/processor/runtime settings
remain different, and invalid responses remain unscored rather than being
counted as correct. The comparisons establish matched raw controls, not a
creator-disjoint real-footage benchmark or causal resource savings.
