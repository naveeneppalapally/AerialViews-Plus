# Offline catalog maintenance and review

`scripts.catalog_maintenance` is a standard-library-only, local/read-only reporting
interface over the existing, versioned YouTube catalog and curation/monitoring
contracts. It does **not** download media, run discovery or the monitor, start a
scheduler, modify a registry, push, create a PR, approve a publication, or change
the production catalog.

Run from the public repository root:

```sh
python3 -m scripts.catalog_maintenance report
python3 -m scripts.catalog_maintenance report --format text
python3 -m scripts.catalog_maintenance report \
  --queue /path/to/isolated/rolling_queue_state.json \
  --monitor-report /path/to/isolated/latest_health_report.json
```

- The bundled catalog (or a fully versioned copy via `--catalog-dir`) is checked
  by the existing catalog validator; proof and gzip digests must match.
- If no matching queue/report snapshot is supplied, health is unknown, not
  zero or healthy. Provide an explicit, isolated snapshot from the existing
  monitor. Its catalog generation, queued IDs, segment IDs, timestamps and
  latest result set must agree. A corrupt or skipped report is blocked.
  The native harness integrity flag and explicit empty error list are required;
  all four exact nonnegative integer counts (total, OK, failed, unknown) must
  match the actual rows. Unknown/infrastructure or invalid results fail closed.
- Queue v1 retains last outcomes, not complete historical coverage by
  playback profile, generation, render surface or physical device. Latest
  report profile/stream probe counts are explicitly scoped to that report;
  a metadata selection, video byte sample or manifest sample is **not**
  rendered video. Selecting separate audio is not verifying its playback.
  Simulated snapshots remain simulated.
- Declared duration is the sum of reviewed intervals, not proof of live
  playability. Revoked intervals are separately counted. Theme labels can
  overlap; repeated source IDs do not imply duplicate reviewed segments.
  Missing country, HDR, independent verification, recent-addition date, or
  intro/outro evidence is not inferred. `source_height` may be the publisher's
  default 2160 even on audit-verified entries; counts explicitly label
  declared-or-fallback heights, not measured resolution. Unsafe text that resembles
  local paths (including relative ../ or ./ and home/storage/UNC paths), URIs or credential assignments
  is omitted from aggregate labels; removal details use a fixed review placeholder
  for unsafe title/channel values. Candidate additions with such labels require
  manual review, without retaining sensitive text in the report. Normal interior
  and spaced title separators such as Tokyo/Osaka and Forest / Lake remain valid.
  Channel labels and POI-title checks
  are heuristics for review, not automatic removal signals.
- Defaults remain 35 requests/day, 4 representative checks and rolling
  batch 25; the inclusive capacity calculation does not increase network
  traffic. `--target-days`, `--daily-requests`, `--daily-sample` and
  `--rolling-batch` change **only estimates**, not monitor configuration.

## Review previews (addition and removal)

```sh
python3 -m scripts.catalog_maintenance removals \
  --queue /path/to/isolated/rolling_queue_state.json \
  --monitor-report /path/to/isolated/latest_health_report.json \
  > /path/to/isolated/removal-review.json

python3 -m scripts.catalog_maintenance additions \
  --candidates /path/to/isolated/marathon_winners.json \
  --audits /path/to/isolated/audit_results.json \
  --audit-observed-at 2026-12-20T09:00:00Z \
  > /path/to/isolated/addition-review.json
```

Use the actual UTC audit observation time, not the illustrative date above.
It is an explicit reviewer-supplied field, not a trusted timestamp embedded
in the older audit format. Unspecified dates only produce manual-review
candidates; older than seven days or future dates are rejected. The modern
full audit, matching identity/channel/title, explicit covered bounds,
blocked-channel registry, AI policy and contradictory rejection checks
must all agree. The staged maximum is 10 candidates per review. Ambiguous
duplicate candidate IDs and POI names go to manual review; previously
reviewed/published entries are not re-added. The accepted audited POI
formatting is conservative and cannot establish geography. Pass
`--private-registry` only for an explicitly provided local registry; it can
add blocks but never override shipped policy. The existing curator keeps
its own retry/resume journal and performs discovery/audit; this tool only
consumes results, and never writes those files.

Removal reuses `evaluate_removal_candidates` with its default requirements:
three independent confirmations, ≥ 48-hour span, ≥ 12-hour intervals,
maximum 10, explicit deleted/private evidence only, matching catalog and
no active widespread incident. Queue confirmation counts are not enough
on their own. A complete latest matching monitor report (≤ 48 hours old),
current failure timestamp and no pause/integrity fault are necessary. Each
candidate's video ID must appear as FAILED in that very report, with the same
eligible failure category and latest independently spaced queue confirmation
at the current report's cycle timestamp. Older queue-only matches stay
awaiting recheck even when still within the 48-hour window; an unrelated fresh
batch cannot refresh or reissue their proposal. Evaluate all IDs using existing
confirmation thresholds, exclude stale or unmatched latest confirmations, and
only then apply the same ten-video cap; historical confirmed candidates never
occupy fresh proposal slots. The report separates
historical threshold matches, currently eligible confirmations, stale/unmatched
matches and the capped proposal capacity.
A report supplied from another host remains unattested local evidence;
simulated inputs can exercise the preview but cannot establish a live failure.
Stale monitoring evidence, extraction or infrastructure uncertainty,
temporary failures and rate limits do not authorize removal.

Both preview types copy only the validated snapshot artifacts into an
automatically cleaned, deeply nested temporary directory, run the existing
publisher and validator on the copy, compare retained proofs/revocations
and confirm the original input remains byte-identical. The preview includes
the exact proposed rows or removals, catalog and evidence digest, resulting
catalog digest, measured balance change and rollback description. The
temporary proposal assets are discarded; no public catalog is rewritten.
There is no external PR or submission adapter. A later separately approved
publisher must revalidate the preview from current trusted inputs.

The default source revision is the local checkout HEAD. Source digest
binding does not attest remote state, local uncommitted code, or deployment.
Use `--source-revision` only for the current checkout SHA.

## Lifecycle and approval previews

`proposal_id` hashes the exact proposed change, evidence digest, source
revision, generation, validation outcome, immutable `observed_at` and
expiration. The observation time comes from the supplied matched monitor report
or the reviewer-supplied audit observation date, never the review/import clock.
Addition evidence also binds the validated source channel ID and candidate/audit
identity even though the public publisher omits those identifiers. No action is
executed even if a local record says "approved". A current preview is
recomputed, not loaded as executable input. If the earlier preview JSON
is supplied via `--prior`, identical IDs indicate a duplicate. A current
incident block always takes precedence over any older proposal's lifecycle and
retains exit 2. Recovery requires strictly newer, fresh success for every
remaining video; mixed results are `PARTIALLY_RECOVERED` and an absent complete
target set is `RESOLVED`. Supersession/recovery of a prior proposal can be
reported independently of a new current preview. Simulated and non-simulated
observations cannot establish comparable recovery for one another.

For a previously emitted native proposal, `--prior` also permits a typed
`prior_invalidation` record for a shared offline review ledger. The native
proposal SHA-256 is recomputed from its bound payload before identifying
the prior; this verifies identity, not authenticity or approval. Fields are:

- `proposal_id`, `kind`, `source_revision` and `observed_at`: the old proposal's
  immutable identity, not the import or review time.
- `mode` (`simulation` or `offline`) and `evidence_level`: the old evidence lane.
- `current_evidence_observed_at` and `current_evidence_level`: the validated
  comparable current observation. Older evidence cannot invalidate a newer proposal.
- `state`: `BLOCKED`, `NOT_REVALIDATED`, `RECOVERED`, `RESOLVED`, or `SUPERSEDED`.
  Partial recovery uses `NOT_REVALIDATED` for the old approval, not a claim
  that every video recovered. A current incident uses `BLOCKED`.

No invalidation is emitted for a tampered identity, a duplicate proposal,
non-comparable evidence lanes, malformed/undated current evidence, or a
different proposal kind. These records withdraw or block earlier review
readiness only; they never create, renew or grant an approval. A newly
validated current proposal retains its separate identity and review state.
 Provide `--approval` to check only a matching local review
record, for example:

```json
{
  "decision": "APPROVE",
  "proposal_id": "<current proposal_id>",
  "source_revision": "<same full source revision>",
  "expires_at": "<UTC timestamp no later than current proposal expiry>"
}
```

The preview may report `APPROVED_FOR_REVIEW_ONLY`, `REJECTED`, `EXPIRED`,
`SUPERSEDED` or `INVALID_APPROVAL`; it does not authenticate a person,
grant write permission, persist approval state or trigger a submission.
Every proposed change still requires the owner's existing separate
approval/publication process and applicable live verification.
`--now` supports deterministic offline checks and is not a trusted live clock.

## Verification and limitations

```sh
python3 -B -m unittest scripts.tests.test_catalog_maintenance -v
python3 -B -m scripts.catalog_maintenance report
```

JSON output has schema version 1, status, summary, metrics, explicit
offline/evidence labels, and errors; text output is for local review. Proposal
commands emit `kind` (addition/removal) even when blocked or incomplete;
malformed input emits the known command kind without fabricating a native
proposal or ID.
Exit 2 identifies rejected/invalid input or a blocked operation, 0 is
an evaluated report or preview (not necessarily success or approval).
No live state, physical device, server, external notification or
production catalog validation beyond the local bundled artifacts is
claimed. Ongoing discovery, audit, monitoring, scheduling, rollout and
physical acceptance remain with their existing systems and permissions.
