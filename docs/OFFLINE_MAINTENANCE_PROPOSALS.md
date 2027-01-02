# Offline maintenance review proposals

This is an optional read-only adapter for existing maintenance evidence, not a
second dependency bot, scheduler, live monitor or repair executor. It works
without credentials, external calls, Android devices or a running Muse
integration. It writes JSON to stdout. It never opens a PR, changes an
application/catalog, applies a patch, checks out a candidate, calls a release
workflow or grants approval.

## Commands

From the reviewed public checkout:

```sh
python3 -B -m scripts.maintenance_proposals inventory
python3 -B -m scripts.maintenance_proposals plan --evidence /private/local/evidence.json
python3 -B -m scripts.maintenance_proposals plan --evidence /private/local/evidence.json --previous /private/local/prior-report.json
python3 -B -m unittest scripts.tests.test_maintenance_proposals -v
```

Use restrictive permissions for local report files and keep any raw diagnostic
evidence outside Git. Do not overwrite a previous report while redirecting
stdout. A blocked command exits 2 with a redacted error, not a successful
compatibility assessment. A successfully produced review may contain blocked
proposals, review requirements, or incomplete evidence. Examining JSON does
not authorize a change.

### Inventory and matching revision

Inventory reads declared version-catalog pins and version-reference groups,
the Gradle wrapper distribution and checksum, Python declared ranges and
the Linux fixture lock, and references in committed workflow files enumerated
from the exact Git tree (.yml and .yaml). It compares both the working-tree and
index path sets and bytes with that committed tree. A deletion, rename,
untracked or newly staged workflow, staged edit, unsafe link or changed evidence
input is explicit drift; the inventory continues to describe HEAD and does not
parse added local workflow contents. The planner refuses drift. It reports preparation
of the existing Renovate policy (still the single bot); it does **not** check
hosted installation/configuration, current registries, transitive resolution,
or security advisory feeds. Missing remote data is `NOT_CHECKED`, not “no
updates” or “no vulnerabilities”. Non-immutable workflow references can be
reviewed separately; production release workflows are never edited by this
planner. The wrapper checksum is declared in source, not proof a distribution
was downloaded and verified.

Consumers must use the returned `source_revision`, `source_digest` in a
version 1 evidence envelope. Digest covers all fixed evidence inputs, including
the stable release trust anchor and decision record. The planner refuses
changed evidence inputs. Unrelated uncommitted files are not adopted or
modified. These checks bind observed input bytes to source; they do not
authenticate a report producer or check every application file.

### Evidence envelope

The following example is a **simulation**, not a real dependency/advisory
observation. Substitute the actual inventory digests and a controlled UTC
clock. Only the fields shown and documented below are allowed.

```json
{
  "schema_version": 1,
  "mode": "simulation",
  "source_revision": "<40 hexadecimal characters from inventory>",
  "source_digest": "<64 hexadecimal characters from inventory>",
  "observed_at": "2027-01-02T12:00:00Z",
  "dependency_updates": [
    {"alias": "ktor", "candidate": "3.6.2"}
  ],
  "repairs": [
    {"kind": "documentation_drift", "evidence_sha256": "<64 hexadecimal characters>"}
  ]
}
```

Optional fields:

- `dependency_updates`: exact known version alias, proposed **stable numeric**
  version newer than the current pin, optional `advisories` list of CVE/GHSA
  identifiers. Group and incompatible-major review only. No generic dependency
  update is automatically generated or executed; advisory identifiers from input
  are unverified prioritization hints.
- `monitor`: native schema 2 YouTube monitor JSON, including timestamp, extractor
  version, execution/integrity flags, counts, rows and incident/recovery fields.
  Only bounded typed results are evaluated. It may support a **suspected**
  extractor incident if at least three distinct failed videos show extractor/
  parser categories while the reported network and harness are healthy and an
  incident is open. Infrastructure faults, rate limits, temporary connection
  faults, invalid counts and stale evidence do not establish extractor breakage.
  Nonempty harness errors, an explicit removal pause (even without an active
  incident), or an incomplete recovery hold candidate preparation. A simulation
  report cannot be supplied in the `offline` lane. The planner never sends a
  heartbeat or unlocks a removal.
- `extractor`: object containing the retained native `inventory` from
  `scripts.extractor_maintenance`, and optionally the corresponding
  `comparison` report. The existing inventory validator checks official
  repository, pin, tag, artifact identity and freshness. An output proposal
  requires an exact candidate/baseline identity. The optional comparison must
  bind the same inventory and fixture digest, report the expected complete
  fixture outcomes, and explicitly indicate no live/Android validation. An
  incompatible candidate is blocked. An internally consistent reported comparison
  is also blocked in the real offline lane: the native report's core JAR hash and
  any self-asserted source revision do not independently prove that the producing
  fork core came from this source. Without independently verified artifact/source/
  run provenance, no actual candidate diff is emitted. Only the **simulation**
  lane may display an inert one-line example explicitly labeled
  `SIMULATED_EXAMPLE_NOT_APPLICABLE`; it cannot request owner approval or
  authorize application. A fresh explicit incident recovery invalidates an
  associated candidate rather than requesting an unnecessary update.
- `stable_review`: native `stable-review.json` from the existing stable-release
  report-only tool. The adapter checks official repository identity, retained
  stable inventory digest and code-reviewed release anchor, exact fork revision,
  bounded expected release ranges and proposal ID. A caller-recomputed digest
  and final SHA do not establish completeness: the real offline lane requires
  the exact ordered commit list from the existing committed local
  `stable_review.read_range` before evaluating any individual commit. Omitted,
  extra, unrelated or reordered commits reject the report. Exact membership and
  changed tree paths must both be verified before a per-commit review proposal;
  if unavailable, emit one **BLOCKED** stable release-range evidence request,
  without reported individual commit candidates. Development head stays
  awareness-only. Prior equivalent/excluded decisions are reused only after
  membership/tree verification and if exact trusted fork blobs and checkout
  bytes still match. Conflict-area hints use existing protected fork path rules.
  A file match is not functional parity. In the simulation lane no actual tree
  check runs, and path-risk illustrations are explicitly blocked/nonactionable.
  No upstream patch, merge, network-enabled stable review or extractor discovery
  runs here.
- `repairs`: fixed taxonomy `dependency_incompatibility`,
  `catalog_integrity`, `unavailable_video`, `invalid_metadata`,
  `monitor_configuration`, `app_regression`, `test_failure`,
  `documentation_drift`. Input is an evidence SHA-256, not arbitrary text,
  filenames, or executable instructions. Outputs are bounded reproduction
  recommendations and required tests. Unavailable-video repair remains blocked
  pending the existing removal-safety pipeline. A digest does not by itself
  prove a regression or root cause.
- `decisions`: retained adverse review records with exact `proposal_id` and
  `decision` value `REJECTED` or `FAILED`. These suppress delivery of
  a candidate patch; they cannot grant approval, accept an unknown proposal,
  or override a security gate. Preserve each complete returned prior report in
  a trusted local store and pass it to the next invocation. No production
  approval state is stored here.

`observed_at` must be UTC and no more than 24 hours old. Where native producer
timestamps exist they must also be fresh and may not exceed the envelope time.
This is an evidence freshness window, not proof the supplied report was genuinely
made at that time. Imported evidence must come from an independently trusted
source; the tool does not access credentials or attest remote observations.

### Proposal identity and lifecycle

A stable SHA-256 proposal ID binds the kind, target, candidate, current source
revision, evidence-input digest, scope and candidate identity evidence. Duplicate
identical proposals collapse, contradictory duplicates fail closed. A repeated
candidate may be reviewed against a prior report through `--previous`.
A prior report in another evidence mode, backwards observation clock or
contradictory same-time monitor result is rejected. The returned monitor
watermark survives an empty/intermediate report. Newer matching recovery
records a recovered incident ID; delayed or replayed observations cannot
reopen that incident. A previously rejected, failed, recovered, expired or
superseded exact proposal stays terminal even when absent for subsequent
runs. The returned tombstone and recovered-incident inventories are each
bounded to 1,024 records; exceeding the cap requires explicit owner-side
reconciliation instead of silently evicting a non-reopening guard. Keep the
latest trusted prior report, including its checkpoint and tombstones: omitting
or editing that state defeats its historical protection. A missing nonterminal
proposal remains not-revalidated, not recovered. No adoption or irreversible
side effect occurs, even when a proposal is ready for owner review.

Each proposed change lists a validation requirement, human action and rollback
instruction. Proposed patch text is dry-run evidence only, accompanied by a patch
SHA-256; stale or rejected evidence must not enter a candidate workflow. A later
reviewer must revalidate the exact base, revision, input, candidate and tests before
any separately authorized action. The adapter has no apply, approve, command,
network or external-write operation.

### Reproduce simulation

The Python tests provide fixtures for reuse in a private integrated simulation.
These contain synthetic comparison outcomes, not real extraction or compatibility
evidence.

```python
from datetime import datetime, timezone
from scripts import maintenance_proposals as mp
from scripts.tests.test_maintenance_proposals import (
    fixture_envelope, fixture_extractor, fixture_monitor, fixture_stable_review,
)

now = datetime(2027, 1, 2, 12, tzinfo=timezone.utc)
inv = mp.dependency_inventory()
evidence = fixture_envelope(inv, now)
evidence.update(
    monitor=fixture_monitor(inv, now),
    extractor=fixture_extractor(inv, now, compatible=True),
)
result = mp.plan(evidence, inv, now=now)
assert result["evidence_level"] == "FIXTURE"
```

The deterministic tests also cover incompatible reports, unbound real core
provenance, monitor faults and explicit pauses, HTTP restrictions, explicit
recovery without update, delayed observation after recovery, adverse-decision
and expiry tombstones across empty reports, fake stable-path overlap, omitted,
extra and reordered stable commits despite a recomputed digest, missing history,
committed YAML inventory with staged/deleted/renamed workflow drift, duplicate
proposal IDs, stale/changed source/candidate evidence, unsafe metadata, malformed
JSON and redaction. They do not prove live service
availability, physical playback, safety of an unexecuted runtime candidate, or
actual production readiness.
