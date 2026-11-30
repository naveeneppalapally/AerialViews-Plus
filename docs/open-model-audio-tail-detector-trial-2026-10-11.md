# Audio tail and transition diagnostic trial

This follows the verified 124/126 whole-source audit tasks. It does not certify pristine footage, complete-source audio or Gemini accuracy equivalence. Heavy media work ran only on Kaggle; existing production outputs and Android playback were not changed.

## Implemented audio timing experiment

`curation/cloud/audio_clock_probe.py` compares exact input seeking with two seconds of pre-roll and post-roll, and an earlier interval as a control. FFmpeg writes to the null muxer; only 16 kHz integer source sample positions, block sizes, timings and hashes are retained. Missing ends, gaps and overlaps remain explicit. There is no silence padding or timestamp rebasing. All required strategies must be present and their measurements must rederive from recorded integer blocks. This tests delivery/decoder timing, not speech, silence or audio quality. The official [ashowinfo and atrim documentation](https://ffmpeg.org/ffmpeg-filters.html#ashowinfo) describes the timestamp/sample diagnostics and trimming mechanisms.

The diagnostic is bound to an exact native inspection window and preparation hashes. Local tests use clock fixtures and mocked subprocesses, not locally decoded media. Failed audio probes are typed decoder artifacts and cannot count as generated model reports.

## Actual server version 42

Local attempt 43 ran on the existing private notebook using CPU only. Fourteen downloaded outputs passed exact identities, receipts, control validation and native-result verification. The worker finished normally in 8.557 seconds, excluding setup. Account GPU allocation did not increase.

The generated 20-second, 24 FPS control has a hard cut at 4 seconds, a fade envelope at 8-12.5 seconds and a nonblack dissolve at 16-18 seconds. All 480 native frame timestamps were accounted for. FFmpeg produced a hard-cut lead. PySceneDetect content and adaptive detectors produced hard-cut/fade leads, but no nonblack-dissolve lead. Threshold detection produced a fade lead. The experimental spatial blend fit produced 19 leads intersecting the fade and six intersecting the nonblack dissolve. Its 25 leads are overlapping inspection hypotheses, not 25 edits or complete exclusion envelopes. Coherent camera motion remains a difficult negative, and real dissolve accuracy remains unmeasured.

YouTube metadata admission failed with `LOGIN_OR_BOT_CHALLENGE_EXIT_1`. No real fade window or real audio probe was decoded in this batch. All three native windows remain pending; the source was not rejected as content. The source-level cooldown and failed attempt were persisted. No credentials, cookies, proxies or challenge bypass were used.

The checkpoint emitter initially withheld failure artifacts because traceback `frames` shared a name with forbidden media payloads. The local protocol now permits only bounded, typed exception stack entries containing a basename, function and integer line number. Raw image/video frames remain prohibited. Authenticated existing failure metadata passes local serialization after this correction; new cloud emission and abrupt crash recovery still need testing. Raw completed cloud files remain unchanged.

## Next comparison

Attempt 44 was accepted as server version 43 on the same existing notebook. It requests a bounded two-T4 Qwen3-VL-8B visual comparison against the previous eight cases. The prior source cooldown is attached from a hash-verified output receipt and checked at admission time. Switching models cannot reset the cooldown. Deferred real footage cannot be replaced by toy controls in a completeness claim. Qwen receives pictures only and cannot establish audio suitability.

Before dispatch, free account quota was checked with paid scaling disabled. The preceding CPU trial's observation was 7.800423 of 30 hours used, zero reserved and reset at 17 October 2026 00:00 UTC. Current quota remains a timestamped API observation, not a permanent balance. The local suite passes 215 tests. No pristine segments or unique exceptional minutes have been approved.
