# Open-model audiovisual review: feasibility and controlled trial

10 October 2026. This is a model and account inspection, not a footage benchmark or an approved production architecture. Local screening remains stopped at the user's request. No model packages, weights or footage were downloaded, no Gemini calls were made, and no cloud job or publication was started for this assessment.

## Decision

Evaluate **MiniCPM-o 4.5, official GPTQ variant**, as the first combined visual/audio reviewer on Kaggle. Compare **Gemma 4 E4B** as a second complete review path, retaining independent audio checks for the sound categories its documentation does not establish. Keep **Gemma 4 12B or unquantized MiniCPM-o 4.5 on Colab** conditional on actual hardware and included compute balance. Do not start with Qwen3-Omni 30B on Kaggle or assume that an 80GB A100 handles arbitrarily long audiovisual requests.

These models are candidates for replacing Gemini's content judgment, including sustained themes, introductions, talking heads, overlay interpretation, intentional camera movement, composition and exceptional/ordinary/unsuitable/uncertain classification. Their support for a modality is not evidence of AerialViews-specific accuracy. Exact boundaries, coverage, audio availability, geometry, duplicate identity and acceptance remain pipeline responsibilities.

## Account and artifact evidence

Read-only Kaggle CLI SDK checks authenticated successfully. The account reported **30.0 GPU hours allowed, 0.0 used, 30.0 remaining**, and refresh time `2026-10-17T00:00:00`. The response did not supply a timezone offset. This is a snapshot, not a reservation. Recheck immediately before dispatch and retain the original user budget of 30 hours per week.

The authenticated model listing returned Google's `google/gemma-4`. This proves catalog availability, not that a particular model artifact is mounted, a GPU is allocated, or inference succeeds. Kaggle announced P100 retirement on 15 September 2026 and continued T4x2 availability; old P100 examples are not a deployment target. Confirm the actual runtime GPU names, free memory and compute capabilities inside the future batch. Two T4 cards do not create one automatically pooled memory space.

Evidence files are in `release-review/open-model-review-20261010/`: `kaggle-quota.json`, `kaggle-models.json`, `model-metadata.json`, and `artifact-check.json`. The latter records public revision-pinned configuration and index metadata, not loaded-model memory. Hugging Face safetensors parameter summaries for packed quantization must not be multiplied by a dtype size to invent a runtime-memory estimate. Some artifacts have no accessible `LICENSE` at the probed filename: distinguish the model card's Apache-2.0 declaration from a verified artifact license file. Qwen2.5-Omni's pinned LICENSE was retrieved and hash-recorded despite its API metadata saying `other`; this conflict is recorded, not silently normalized.

## Models compared

| Model | Documented capability | Resource evidence and decision |
| --- | --- | --- |
| [MiniCPM-o 4.5 GPTQ](https://huggingface.co/openbmb/MiniCPM-o-4_5-GPTQ) | Combined video/audio inputs, visual understanding, OCR and sound/speech tasks. Publisher declares Apache-2.0. | Publisher reports about 11GB versus about 19GB for its unquantized comparison. The pinned index lists 8,465,892,132 weight bytes; neither number proves peak memory for our inputs. First Kaggle fit candidate with bounded inputs. GPTQ kernel, FP16 adaptation and audited custom code must be tested. |
| [Gemma 4 E4B](https://ai.google.dev/gemma/docs/core/model_card_4), [official QAT artifact](https://huggingface.co/google/gemma-4-E4B-it-qat-w4a16-ct) | Images/video frames plus native audio, particularly documented ASR and translation. Apache-2.0 declared. | Google's general table estimates 17.9GB BF16 and 4.5GB Q4 loading memory. Those generic figures do not prove this mixed-precision QAT artifact's peak memory. Audio limit 30 seconds; video guidance 60 seconds at 1 FPS. Second Kaggle challenger after actual fit test. Environmental/music defect detection remains an experiment. |
| [Gemma 4 12B](https://huggingface.co/google/gemma-4-12B-it) | Same native audiovisual modalities; Apache-2.0 declared. | General BF16 loading estimate 26.7GB excludes context growth. Plausible Colab A100 candidate, not a guaranteed long-video fit. Same documented audio/video limits require subdivisions. |
| [Qwen3-VL 4B](https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct) / [8B](https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct) | Visual/video understanding, timestamp grounding and OCR; Apache-2.0 declared. | No native audio reviewer in this path. The 4B pinned index lists 8,875,631,616 BF16 weight bytes; a bounded FP16 trial is plausible on T4, not measured. Only use as a complete review path alongside continuous audio inspection. Keep as fallback rather than installing every candidate. |
| [Qwen2.5-Omni 3B/7B](https://huggingface.co/Qwen/Qwen2.5-Omni-7B) | Joint video/audio and sound/speech understanding. | Publisher minimum BF16 numbers: 3B needs 18.38GB at 15 seconds and 28.22GB at 60 seconds; 7B needs 31.11GB and 60.19GB respectively. Publisher says practical use is generally at least 1.2 times those figures. A short 7B trial on an actual 80GB A100 is plausible; do not assume single-T4 fit or hour-long prompts. |
| [Qwen3-Omni 30B](https://huggingface.co/Qwen/Qwen3-Omni-30B-A3B-Thinking) | Joint visual/audio reasoning. | Thinking variant's documented minimum BF16 footprint: 68.74GB at 15 seconds, 77.79GB at 30 seconds, 95.76GB at 60 seconds. Instruct is larger. Not the first Kaggle or 80GB Colab choice. Quantized deployment would be a separate verified experiment. |

Google's 31B and 26B Gemma 4 variants do **not** have native audio input. Larger parameter count alone does not satisfy a complete audiovisual review. Gemma's documented sound support must not be generalized from speech recognition to reliable absence-of-speech or music-quality judgments.

The MiniCPM publisher's comparisons with Gemini are general benchmark reports, not validation of pristine aerial segments. They do not establish precision on tiny persistent logos, late intros, changing themes, subtle edits or exceptional composition. No quality or performance gain is claimed here.

## Runtime compatibility

MiniCPM's examples pin Transformers 4.51.0 and tested Python 3.10; Gemma 4's video guide uses Transformers 5.10.1 or later. Isolate their environments/processes in the future trial instead of installing incompatible packages into one shared interpreter. Review and pin all custom code required by MiniCPM's `trust_remote_code` before running it. Preserve model, code, processor, quantization, prompt/schema/policy and dependency revisions in every audit identity.

[Standard FlashAttention-2](https://github.com/Dao-AILab/flash-attention#nvidia-cuda-support) targets Ampere/Ada/Hopper; Turing support is a separate implementation with a subset of features. Do not run an expensive compile or copy BF16/A100 examples on T4. Test FP16 and supported SDPA/eager execution first. [bitsandbytes](https://huggingface.co/docs/bitsandbytes/main/en/installation) documents NF4/FP4 support on compute capability 6.0+, including T4, but this does not prove a model's layers or processor work with that backend. FP8 checkpoints are not a blanket T4 solution.

## Coverage and input design

None of these self-hosted models has the Gemini API's documented native YouTube watch-URL audiovisual integration. A URL in a processor example refers to retrievable video media, not proof that a YouTube watch page can be decoded. Retain source identity and independently confirm duration before inspection. Supply video frames and the actual audio track through the cloud retrieval/decoding adapter; do not infer silence from missing transcripts. No signed-creator-contract or local-original requirement is added by this proposal. Existing unresolved adapter access and platform eligibility checks are separate from model capability and remain release gates.

Process transient media in cloud memory/pipes without saving original MP4s or raw frames into Dataset outputs. Existing FFmpeg/geometry/OCR code can supply evidence, but helper libraries must be checked for implicit downloads, extraction and retained temp files before adopting them. Dense cut/transition detection examines the entire candidate timeline, while the model uses bounded subdivisions with source PTS and resolution/FPS recorded. Small overlays require targeted high-resolution regions, not merely sparse full-frame thumbnails.

Start the fit experiment at **20-second audiovisual subdivisions with 2-second overlap**, within Gemma's 30-second audio limit. This is an experimental compute unit, not a playback length or detector minimum scene length. Account for the final subdivision and all overlap in an explicit coverage manifest. Review every subdivision of a proposed 180+ second interval; retain independent geometry/cut/audio checks across subdivision seams. Preserve defects as exclusion envelopes, refine boundaries and apply justified inward margins before recomputing minimum duration. Never concatenate disconnected clean islands.

Require the same validated candidate identity, absolute-source coordinate system, finite ordered in-range timestamps, enums, timestamped evidence, aesthetic rationale, uncertainty and complete response requirements as the existing audit contract. Model silence, missing JSON fields, context truncation, missing audio, uncovered ranges or infrastructure errors cannot approve. Keep inaccessible and retryable work separate from content rejection. Exact response caching must include the media revision and every processing setting, and must never reuse Gemini evidence as an open-model approval.

## Finite future trial

Use the existing private notebook, not another new notebook. The proposed manifest `release-review/open-model-review-20261010/trial-plan.json` does not execute anything. No Gemini or Kaggle API token is embedded in notebook code. Model inference does not need a Gemini Secret. Cloud output checkpoints plus a local CLI fetch can avoid requiring a Kaggle write credential merely to perform inference; durable interrupted-run recovery still needs tested external receipts, not only `/kaggle/working`.

1. Recheck budget, existing notebook/job state and permitted workload. Allocate at most 45 minutes to dependency/kernel/load/input fit checks. Record hardware, driver, exact packages, weight bytes, startup and peak CPU/GPU memory. Stop on incompatibility without cycling through every model.
2. First trial: MiniCPM-o GPTQ. Second: Gemma E4B only if the first phase leaves budget and an isolated runtime is available. Total initial reservation **2 hours**, inclusive of setup and transfers while attached, within the confirmed 30-hour allowance. Wall-time allowance is not assumed equal to charged GPU-hours: record before/after account usage.
3. Use a target of 16 fully annotated windows: four each exceptional, ordinary, unsuitable and ambiguous, split by creator and footage family. These are planned counts, not an existing gold set. Include tiny/intermittent logos, late introductions, a cut/dissolve crossing a subdivision seam, letterboxing, poor exposure/compression, multilingual or quiet speech, natural movement, distant people, changing/coexisting themes, clean islands beyond hour one, and reuploads.
4. Match the full review policy, inputs, bounds and resource cap. Use retained Gemini results only where exact identities/settings are compatible and an independent reference annotation exists. Legacy provisional labels, YouTube Ask responses and synthetic fixtures are not ground truth.
5. Record unique exceptional minutes, first-approval latency, theme precision, false rejection, missed overlay/speech/cut contamination, boundary error, retrieval/decode/inference latency, peak RAM/VRAM, measured GPU/CCU consumption, retries and manual intervention. Report setup/fit tests, synthetic results and live-footage results separately, with denominators. Small pilot results cannot prove production precision.

No live references have been annotated by this assessment. No approved URL/window, quality score or speedup is invented. The next executable batch requires adapter validation, pinned dependency/custom-code inspection and complete reference inputs; passing a model-load test alone does not authorize publishing approvals.

## Sources and verification limits

- [Kaggle model listing](https://www.kaggle.com/models/google/gemma-4/) and authenticated CLI account/model queries recorded locally.
- [Kaggle P100 retirement announcement](https://www.kaggle.com/product-announcements/735239): search indexing exposed the announcement text; the full page did not render through the web fetch. Actual assigned hardware is unverified until the future runtime reports it.
- [Gemma model capabilities and input limits](https://ai.google.dev/gemma/docs/core/model_card_4), [loading-memory estimates](https://ai.google.dev/gemma/docs/core), and publisher model pages linked in the table.
- [Colab limits and AI-plan benefits](https://research.google.com/colaboratory/faq.html): the user's actual balance, expiry and A100 allocation were not accessible to this CLI check.

JSON metadata was parsed and revision-pinned artifacts were inspected without inference. This assessment does not run repository model tests, Android builds, production catalog publication, installations or local video processing.
