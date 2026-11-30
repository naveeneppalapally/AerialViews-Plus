# Whole-source audit and private checkpoint verification

These are measured experimental results, not pristine approvals or Gemini accuracy equivalence. The production catalog, Android app and other notebooks were not changed.

## Version 40 result

The existing private `aerialviews-cpu-library-inspection` notebook completed normally. Its 142 downloaded files passed the full output receipt check and exact runner, helper and auxiliary identities. Raw responses were reparsed into the source coverage ledger and island harvester.

The 1,121-second source requires 126 tasks across two inspection heads. There are 104 completed, schema-valid EOS responses, accounting for 936 unique source seconds with both heads. Twenty-two tasks remain pending over the last 185 source seconds. They were deferred at the finite admission deadline; no attempted transport or inference failure and no invalid response occurred in this batch. Completion of the batch does not imply completion of the source.

Every inspected temporal window received an `ORDINARY` aesthetic judgment, with no sufficiently long exceptional nomination. This is a model result without independent quality truth. Some rationales describe changed scenes or end in partial prose; format-valid outputs do not establish reliable aesthetic grading or defect absence. Focused reports supplied two transition findings and one title/intro finding, but their absence findings are not independent watermark or speech proof.

| Measurement | Actual result |
| --- | --- |
| Unique joint source core accounted | 936 seconds, or 15.6 minutes |
| Fresh measured input/output tokens | 732,820 / 27,120, including both heads and overlapping context |
| Median successful inference | 43.582 seconds per request |
| Median recorded real retrieval/decode | 15.274 seconds, excluding the separately recorded preflight |
| Fresh real decodes / context reuse | 51 / 53, plus one separately measured preflight decode |
| Account allocation delta | 1.658061 hours, not GPU utilization or summed device activity |
| Largest per-device allocated VRAM peaks | 11,536,093,184 / 14,268,417,536 bytes |
| Lifetime process RSS peak | 22,335,184,896 bytes |
| Gemini requests / pristine approvals | 0 / 0 |

The post-run account quota was 7.411224 of 30 hours used, zero reserved, with paid scaling disabled. This is a timestamped observation, not a permanent remaining-balance guarantee. Dispatch rechecks quota and reset before every GPU run.

## Resume packaging correction

Embedding all checkpoint JSON in code produced a 14,451,608-byte notebook. Submission returned HTTP 400; the response body was not captured. The server still reported completed version 40 afterward. A size-related rejection is an inference, not a captured server error message. The rejected attempt and its intent are preserved at `attempt-41`.

The correction separates code from metadata. `curation/cloud/resume_inputs.py` creates a deterministic opaque ZIP containing the exact normalized source records and their receipt. Bundles contain no raw videos, images, audio, credentials or approvals. Restoration verifies the archive digest, exact members, member digests, bounded expansion and safe paths before installing dependencies or loading GPU weights. Private versioned inputs require a matching remote round-trip receipt.

The dedicated Dataset `naveeneppalapally/aerialviews-open-model-checkpoints` was created privately through Kaggle CLI and independently checked with the authenticated API. Version 1 contains one 1,438,688-byte opaque checkpoint with 127 metadata members. Downloading that version reproduced SHA-256 `ab9e94d27d3149c31e7e428cbb9174edff5b07187b92f55cbb1ac301389ca1da`. Privacy and version were rechecked. No existing production or Gemini-review Dataset was modified.

The corrected notebook is approximately 343 KB. It attaches that exact private Dataset version, preserves the frozen model request identities and resumes only pending work. A local 900 KB code submission budget now prevents oversized packages from reaching the API. Native CPU recovery uses the same external-input path when its metadata exceeds that code budget.

Receipt normalization now uses authenticated receipt order rather than filesystem enumeration. This avoids changing the normalized receipt bytes across preparation and independently stored bundles while preserving every actual record byte.

## Actual resumed run

Local attempt `attempt-42` was accepted as **server version 41**, on the same existing notebook and account, with a 3,000-second child limit and 3,900-second server cap. Attempt numbers and server versions differ because the previous submission was rejected. No new notebook was created.

The metadata collector is running separately using Kaggle CLI. The first two fresh reports cover `[936000,956000)` ms. Their received bytes and packet receipts were validated; the current runtime exactly matches version 40. The existing source validator successfully carries 104 historical reports, then reparses the two fresh responses. Both heads now account for 954 source seconds, with 20 tasks pending. This is a live observation, not the final Kaggle output verification. The first resumed task starts at 936 seconds, so it is not repeating the earlier prefix.

Historical input records are not retransmitted through logs as fresh checkpoint work. They remain in the verified private input. New packets retain exact run binding, source candidate identity, byte checksums and explicit nonpublication scope. Complete local packets can be reconstructed independently of subsequent fragments; normal private Dataset upload/download and live collection are now measured separately.

This proves the normal remote checkpoint round trip and early resumable cloud execution. Abrupt container termination recovery, server crash-log retention and remote persistence of newly collected tail records remain untested. The next completed output must still be fetched and checked before another notebook dispatch.

## Verification and remaining gates

The lightweight suite passes **205 tests**. New checks cover deterministic input bytes, member/receipt revisions, private identity, corrupted/duplicate/traversing/symlink archives, preserving missing subdivisions, excluding synthetic source seeds, restore-before-model setup, code/data separation and receipt order independent of filesystem order. Prior native CPU recovery tests now exercise the external metadata input path instead of embedding large frame-clock JSON into code. The tests do not establish visual quality or remote crash recovery.

The remaining source tasks run first. The prepared CPU detector comparison then tests the nonblack-dissolve experiment and its misleading motion leads. The matched Qwen visual trial remains undispatched. Native-detail overlays and 4K/HDR inspection, independent audio qualification, complete exclusion envelopes and post-trim duration, duplicate footage, real creator/footage-family-disjoint reference accuracy and abrupt recovery remain release gates. No source or segment was certified pristine and no production result was published.
## Completed server version 41 follow-up

Attempt 42 finished normally on the existing private notebook. All 143 output files were downloaded, with exact runner/helper/auxiliary identities, private input receipt and output checksums verified. Reparsed response evidence accounts for 124 of 126 required tasks and 1,101 of 1,121 source seconds across both heads. Twenty fresh completed model responses extend the 104 historical reports without repeating the prefix. The final focused request reports incomplete audio coverage; its temporal partner remains pending under source cooldown. Both are operational retry states, not content rejection.

The measured account GPU allocation increased by 0.3891988889 hours. The account reports 7.8004233333 of 30 hours used, zero reserved and paid scaling disabled. These are account allocation figures, not utilization measurements. Sixty-two valid temporal responses report ORDINARY; their aesthetic accuracy has not been independently established. There are zero approvals and zero exceptional minutes delivered.

The local evaluator initially rejected the stored ledger because historical task IDs followed a different filesystem iteration order. Membership comparison now normalizes only that unordered field and rejects duplicate, missing or changed IDs while retaining exact checks for all other fields. Raw cloud artifacts remain unchanged. The lightweight suite passes 206 tests; no local inference or media decoding ran. Full-source audio completion, native-detail defect validation and disjoint real reference evaluation remain release gates.

