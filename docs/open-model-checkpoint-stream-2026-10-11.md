# Metadata checkpoint collection experiment

This implements an optional recovery transport for the existing private notebook. Server version 41 has emitted real metadata checkpoints, and a private Dataset upload/download round trip has been hash verified. Server log retention during abrupt termination and recovery from an abrupt remote failure remain unproven.

Follow-up: [the source resume and private input verification](open-model-source-resume-verification-2026-10-11.md) records the private Dataset round trip, accepted server version 41 and live checkpoint packets. Abrupt termination recovery remains unproven; the current lightweight suite passes 205 tests. The implementation and preparation milestones below retain their original measurement context.

## What changes

Finished notebook outputs already provide checksum receipts. They do not prove that completed model results survive termination before notebook output persistence. The new optional `--stream-checkpoints` wrapper emits allowlisted JSON artifacts in bounded compressed packets as each window is recorded. Model workers and their request identities remain unchanged. The completed version 40 package is immutable and does not contain this feature; version 41 enables it.

`curation/cloud/checkpoint_stream.py` binds packets to one prepared run, artifact name, monotonic file sequence, byte lengths and SHA-256. A collector writes a file only after every fragment has arrived, decompression has completed within the byte budget and exact bytes match the hash. Replayed packets cannot roll a newer file back. Missing fragments never become resumable records. File and directory fsync plus atomic replacement persist complete files locally. The collector can restart from its matching completed-state manifest; checksum contradictions fail closed. Interrupted multi-file filesystem commits require replay or diagnosis rather than silently accepting inconsistent state.

Only allowlisted metadata may enter this stream. Credentials, signed delivery URLs, raw pixels/audio/media fields, data URLs, nonfinite values and approval/publication authority fail preflight before a file emits packets. The source resolver already retains delivery URLs only in RAM. This is a transport for inspection evidence, not a model approval channel. Its hashes are integrity checks, not signatures or independent quality truth.

`scripts/collect_open_model_checkpoints.py` checks the exact dispatched notebook hash and private notebook identity before collecting. It can replay a saved log or follow the existing notebook using Kaggle CLI. Following has a bounded deadline and terminates only the local observer process. It never cancels, restarts or pushes a kernel. Account credentials stay with the local CLI and are never uploaded to worker code.

The collector's local output receipt covers the actually completed files. It is explicitly not a remote Dataset receipt. Exact-request resumption continues to use the existing worker validation and receipt contracts; operational failures remain pending, and captured historical evidence is not current-source certification.

## Evidence so far

Eight new lightweight tests cover interrupted/out-of-order fragments, collector restart, duplicate and older packet replay, releasing stale partial groups after a newer complete revision, source/filename/header/hash contradictions, decompression and line/memory limits, blocked credentials/media/approvals, unchanged-file emission and binding to a private prepared notebook. The current suite passes 198 tests. These tests do not establish Kaggle log retention or remote recovery.

A separate local measurement serialized one authenticated version 39 temporal report, containing 98,220 bytes of existing cloud metadata. It produced six packets, each no larger than 3,308 characters, and restored the original bytes exactly under a verified output receipt. No model inference, decoder or new footage result was produced by this measurement.

The next isolated CPU detector trial can exercise the emitter and local collector without GPU inference or notebook secrets. Its native comparison remains an experiment with zero approved segments. A subsequent test must establish server log behavior during controlled termination and persist a hash-verified private Dataset snapshot before claiming remote recovery. No production Dataset or catalog should be repurposed for this experiment.

## Prepared operation

After version 40 is terminal and its output is fetched and verified, prepare/resume remaining whole-source requests with unchanged worker identities. Enable checkpoint streaming only in the new wrapper, then collect its private metadata with the exact new attempt path:

```sh
python3 scripts/collect_open_model_checkpoints.py \
  --attempt release-review/open-model-review-20261010/NEW_ATTEMPT \
  --output release-review/open-model-review-20261010/NEW_ATTEMPT/streamed-checkpoints \
  --follow --max-seconds 3600
```

The command is an operating example, not evidence of an actual dispatch. A package without checkpoint opt-in is rejected by the collector. Local collection, normal cloud output resumption and independently durable remote checkpoint recovery must remain separately reported.
