# Weekly upstream review

This is a separate, report-only monitor for [theothernt/AerialViews](https://github.com/theothernt/AerialViews),
not an update bot. The reviewed activation change adds the Monday timer; **the writer and daily enrollment remain disabled by default**. It does not depend on or share credentials with the existing 09:00 IST Automation Health Report.
The checker can later monitor this workflow via public Actions evidence only; both heartbeats, PR #15 and the Vivo stay separate.
Renovate still tracks dependencies separately. Nothing here merges, cherry-picks, patches code,
starts YouTube extraction, opens an issue, or sends email or pings.

## What the report can verify

- Use the fixed public upstream repository ID `247770158` and default branch `master`. Compare
  the last successfully reported upstream SHA with a pinned current SHA. Verify fast-forward
  ancestry, commit totals, every expected page, unique IDs, and presence of the target SHA.
  Ignore response redirects and links; fail if the pinned identity or branch changes.
  Do not check out or execute upstream code.
- Validate the first page's net changed paths, including both names of renames. A count at
  GitHub's 300-file limit is ambiguous and fails closed. Compare names with the trusted fork
  checkout; a matching path does **not** prove a conflict. Range totals can omit intermediate
  edits later reverted. For each single-parent commit, also report changed paths (three examples;
  the verified commit link shows the rest), independently derived from Git's tree objects.
  [GitHub compare API and limits](https://docs.github.com/en/rest/commits/commits#compare-two-commits).
- Fetch only commit/tree metadata for the pinned upstream tip into a fresh bare Git repo.
  No upstream checkout, hook, text converter, or executable is used; the Git child receives no
  token or inherited credential configuration. Compare exact paths, object IDs, modes, and
  deletions against the fork's current tree. Identical resulting files can establish that the
  *file result* is present after a rebase, cherry-pick or squash; not that behavior is compatible.
  Compare the last 128 reachable fork commits for identical SHAs or exact single-parent tree
  edits (before and after). If a backport was later reverted, show its historical match **and**
  that current files differ. An adapted change on a different file base, an older historical
  match or a merge can remain **review**, never “definitely missing.” A data-fetch failure is
  incomplete: no report is committed and the cursor does not advance.
- Separately label sanitized subjects and shared-path risks as heuristics. Use those labels to
  triage bugs, security, playback/Media3, TV compatibility, performance/memory, UI/settings,
  dependencies, new features and docs. Check curated playback, NewPipeExtractor, Projectivy,
  catalog, Firebase, the fork update checker, release/signing, and automation before adopting changes. The
  report does not establish semantic compatibility. Only inert display text and links built
  from verified SHAs are shown, not raw patches, user metadata, or credentials.

## Example (real read-only preview, 17 December 2026 UTC)

[Upstream range 6f5276be → d9909d4e](https://github.com/theothernt/AerialViews/compare/6f5276be297b6283c0e4f59deeece75ec1a61c86...d9909d4e1cab2e7cc2ee96120d9836eb2acaba44):
**8 commits, 35 net changed files, 28 changed/renamed path names present in the fork.**

- **Review first:** [UI crash fix](https://github.com/theothernt/AerialViews/commit/b6db250aa5fed9baec02583fc5e63a54db5a5744)
  and [video fix behind a toggle](https://github.com/theothernt/AerialViews/commit/6df68cea6683f52e5bc165b1d4a8c93fdb3efca5).
  The range touched shared player/screensaver paths, so check trimmed YouTube playback and
  Projectivy regressions before adapting anything.
- **Consider separately:** [preference reset](https://github.com/theothernt/AerialViews/commit/dfb4c65bc5403c1f7893b260f7b7d4374c46875d)
  and [benchmark/profile refresh](https://github.com/theothernt/AerialViews/commit/fb8dec2db33c875078f000c25454d164da9e299d).
  Settings migration and real device performance need fork-specific evidence.
- **Defer:** [upstream version bump](https://github.com/theothernt/AerialViews/commit/63307885fdb78296ff427d9c59724d6e1702889e).
  Shared Gradle changes are a review cue, not evidence that NewPipe or Firebase changed.

A follow-up comparison on 20 December verified [13 commits and 55 net changed files](https://github.com/theothernt/AerialViews/compare/6f5276be297b6283c0e4f59deeece75ec1a61c86...d1eae7ef36fd78c70acb2ee9dcc693983953ea22);
38 changed path names were shared with the fork. None of the 13 commit results exactly matched.
Inspect the [platform crash guard](https://github.com/theothernt/AerialViews/commit/d1eae7ef36fd78c70acb2ee9dcc693983953ea22)
before considering the Gradle/library updates. An exact mismatch does not exclude a manual backport.
The cloud's anonymous API quota was exhausted; verified GitHub comparison data and actual Git
trees were fed to the same report logic locally. This was not a hosted workflow run. No issue
was posted and no durable state changed.

## Checkpoint safety and cost

The manual preview remains read-only. The dormant v2 weekly producer retains two independently
named artifacts: development Markdown and the stable review bundle. The latter includes its
public prior inventory and run-bound JSON, Markdown and checksums. Neither contains a private
state file. A dependent job checks the completed producer's exact attempt, SHA, repository,
branch, required steps and upload windows, downloads both archives by verified ID, and checks
their GitHub digests, sizes and contents. Only then does it re-read the complete official
release inventory, peel all tags again, and re-read the development tip. A moved tag or missing
release stops the writer even if the highest version and development tip are unchanged.

A development change, stable-only change, or both results in one write to
`upstream-joint-v2.json`, by Contents API blob compare-and-swap. No-change requires the same
evidence and no write. The writer reads back what was persisted and retains a small public
outcome binding both report IDs, archive hashes, SHA, run, attempt, producer job and inventory
digests, plus private GET read-back revision and domain-separated blob fingerprints (no private state contents). This is an observation receipt, never permission to import or advance a review decision.
No read or write failure initializes storage. Lost acknowledgements are resolved by reading the
exact desired state; competing receipts are not interchangeable. Previous snapshots remain in
the private Git history. A copied-back older file fails the parent-blob and revision checks.
The Contents API CAS compares file blobs, not the entire branch ref. Never race a restore or manual edit against an active writer. Do not force-push, delete, or re-create that history: an in-repo checksum cannot detect an
administrator rewriting the whole repository. Keep an independently trusted backup.

No new service or release. While the writer is disabled the timer skips both weekly runner jobs. If activated, the two public
standard-runner jobs are capped at 7 + 4 minutes per week (44–55 job minutes across 4–5
runs before runner billing rounding; an upper estimate, not a benchmark). Three small
artifacts are retained for 14 days. The daily read-only checker makes approximately nine
additional requests per complete observation (workflow, runs, jobs, three listings and three
archive downloads); existing budgets remain in force. Check storage allowances before
activation. [GitHub Actions billing](https://docs.github.com/en/actions/concepts/billing-and-usage).

### Integration with Phase 4/5

A separate, opt-in row in the existing checker tracks only scheduled, protected-main comparisons
after a declared first Monday at **04:35 UTC / 10:05 IST**. Each slot has **24 hours** of grace
for GitHub scheduling delays, fixed to Monday rather than the previous run's start. The first
daily check after Tuesday 04:35 UTC can report a missing run. A delayed checker further delays
detection. GitHub does not expose the original nominal slot for a run delayed a whole week.
Manual previews, issue-triage previews and pre-enrollment history cannot establish success or recovery.
Empty enrollment, a missing cron, or deliberate opt-out does not open or close incidents.
Only the exact lowercase `true` opts in. With enrollment present, a nonempty invalid switch is
incomplete; it is not a pause. A verified GitHub inactivity or fork-policy disablement of an
enabled, enrolled schedule opens one tracked incident even before its first due date. It has no
synthetic run ID. A manual GitHub disable is shown separately, and neither it nor re-enablement
clears an existing incident. Recovery requires a fully verified scheduled run started after the
last observation of involuntary disablement. Confirmed disablement does not by itself invalidate
an otherwise complete checker heartbeat.

The v2 checker verifies both retained archives during their exact step windows, validates
the release inventory and decision continuity, and independently matches the completed writer's
outcome receipt to both artifacts. A manual preview, legacy report, skipped writer or green job
alone cannot authorize a recovery. The daily job has no access to the private upstream repo.
Reports past retention never prove recovery. The checker trusts the protected producer and the
outcome of its checked write; it never opens the private cursor to double-check it. A retained
report without a successful checkpoint write is not success. A rate-limited or partial Actions
response is unknown, not an absence or recovery. Until explicitly enrolled, this scope has no effect on overall completeness, delivery or the
heartbeat. With the schedule switch explicitly enabled, a nonempty malformed enrollment (including
a non-Monday date) is incomplete, not a harmless opt-out. Such configuration and unavailable/partial evidence follow the normal checker
policy: preserve existing incidents, record other confirmed failures, withhold recoveries, external
delivery and the success heartbeat until a complete observation. A confirmed weekly failure uses the
existing ledger, deduplication and grouped failure/recovery notifications. No upstream-specific mailer.

### Owner activation and emergency shutdown

1. **After review and separate approval:** create an empty owner-controlled private repo
   `AerialViews-Plus-Upstream-State` with no README, workflows, application files or credentials.
   Do not reuse daily incidents, release allocations or signing storage. From the reviewed checkout
   run `python3 -B -m scripts.upstream_joint bootstrap --directory /new/private/directory` with
   `umask 077`. Review the official release IDs, publish times, tag objects and commits, plus
   the development SHA. Bootstrap approval acknowledges what was **observed**, not 1.9.1 parity.
   Leave reviewed and integrated IDs null. Commit only the generated `upstream-joint-v2.json`
   as the root commit of private `main`; preserve its namespace, root commit and verified backup
   privately. Block force pushes/deletion where available without billing; only the owner and
   dedicated writer may update this repo. If history or an older v1 ledger already exists,
   **stop**: preserve it for explicit migration/reconciliation, never overwrite or reinitialize.
2. Create a fine-grained expiring token: owner account → Settings → Developer settings →
   Personal access tokens → Fine-grained tokens; select **only** this private repository,
   Metadata read-only and Contents read/write. All other permissions: none. In the public fork
   create the `upstream-monitor` environment, restricting deployments to `main` (which must be
   protected). Store only its four environment secrets: `AVP_UPSTREAM_STATE_REPO` (full name),
   `AVP_UPSTREAM_STATE_REPO_ID` (verified numeric ID), `AVP_UPSTREAM_STATE_NAMESPACE` (private
   bootstrap value), and `AVP_UPSTREAM_STATE_TOKEN`. Do not place values in a workflow,
   report, command history or daily environment.
3. Only after separate activation approval merge the timer change and set the public repository variable `AVP_UPSTREAM_SCHEDULE_ENABLED=true` (exact lowercase).
   Keep daily enrollment unset. On the first natural Monday at 10:05 IST, independently
   verify the workflow/run/attempt/branch/SHA, both GitHub artifact hashes and the redacted
   outcome versus the private revision, parent and both prior decision IDs. For no change,
   the private revision must be identical. No manual run substitutes for this.
4. After that proof and separate daily-enrollment approval, set the repo variable
   `AVP_UPSTREAM_HEALTH_ENROLLMENT=v2:461608192@YYYY-MM-DD` for the agreed first Monday (UTC).
   Confirm the workflow numeric ID via the API and path `.github/workflows/upstream-monitor.yml`.
   Do not use legacy enrollment syntax for the joint workflow: V1-format enrollment is not V2 proof. Keep the existing 24-hour grace/incident storage;
   no extra mailer, heartbeat or daily schedule. Verify the next natural daily observation.
5. To pause, set the switch to `false`, cancel an in-flight writer if applicable, and remove
   the cron in a reviewed change. Clear enrollment to stop watching only this scope. Existing
   incidents do not recover on disable. Preserve all records and deduplication; investigate
   stale/missing/corrupt state against trusted history and backups with the writer disabled.

## Stable releases and integration (report only)

Development reports describe unreleased changes; they never authorize an import. Normally
evaluate an integration only after an official, non-preview release. Early critical fixes need
separate owner approval. The stable-release planner is local/read-only, not a cron or writer:

```sh
python3 -B -m scripts.stable_upstream --bootstrap-preview > initial-preview.json
python3 -B -m scripts.stable_upstream --previous trusted-observation.json > candidate-preview.json
```

Use different files; never redirect over the trusted observation. On failure discard the
candidate, **not** the prior checkpoint. On the first scan there is no historical backlog
and both owner decision cursors are null. The report includes the separately observed
development SHA, every official stable release ID, publication time, exact tag object and peeled
commit, the highest numeric stable version and every newly seen stable ID (including an
older-version backport). `since_integration` lists higher numeric releases, not proof that
their changes are absent in the fork. Without an approved integration baseline it is null.

The planner verifies the numeric repository identity, reads bounded release pages twice, filters
legacy preview tags/titles even when the release flag is false, and resolves only the verified
numeric tags using a fresh bare Git repository. It does not check out upstream files. Moved or
replaced tags, missing previous releases, duplicate version aliases, contradictory release data
or exhausted budgets require human review. The inventory digest detects accidental damage;
it cannot authenticate a restored or rolled-back report. Use a trusted private revision history.
Only an owner-approved review can change `last_reviewed_id`. Set `last_integrated_id` only
after verified functional integration and approval; for now leave it unset. Reading the report
never changes either decision.

Scheduled v2 uses this same planner and never advances reviewed or integrated IDs.

### Read-only compatibility report

The existing owner-only preview additionally runs:

```sh
python3 -B -m scripts.stable_review --directory new-output
```

This compares *peeled release commits*, never the unreleased master tip. Its default
trust anchor is the code-reviewed `docs/upstream/observed-stable.json`: 37 releases
through 1.9.1, **observed only**. Neither reviewed nor integrated is set. The manual
workflow does not have access to private state, even if it exists. To use a later
owner-controlled inventory locally, pass `--previous TRUSTED-FILE`; public artifacts
are not authority to set either decision. With no reviewed cursor, the explicit audit
floor is 1.8.6. Earlier history is not certified. New backports are included even if the
highest version stays unchanged; divergent or unusually large comparisons, missing
predecessors, or incomplete metadata require manual reconciliation, not “no changes.”

The new directory contains Markdown, a per-commit JSON matrix with affected files,
risk, action and tests, the candidate observation, and a SHA-256 checksum manifest
(written last; a missing manifest means incomplete). The local command refuses to
overwrite an existing directory. The manual artifact name contains run and attempt;
JSON binds those to the checkout SHA. An identical set of stable/decision/checkout
evidence yields the same proposal ID even if the development branch advances.
Check this ID before opening any proposal; the preview itself opens no PRs.
Checksums detect file damage, not authenticity or genuine hosted execution.

Exact resulting file blobs/modes prove only matching source changes. Selected adapted
fixes have reviewed evidence in `docs/upstream/stable-decisions.json`; if a pinned
source or test changes, the result returns to **insufficient evidence** until reviewed.
The other rows are leads, not inferred missing behavior, and no row authorizes integration.
Keep XML overlays and fork-specific sources, providers, updater and diagnostics. Never
import a global crash handler or unreleased upstream code.

**Activation boundary:** the timer is proposed separately; the joint writer and daily verifier remain opt-in. Neither the original
manual previews nor an offline rehearsal are natural scheduled production proof.
