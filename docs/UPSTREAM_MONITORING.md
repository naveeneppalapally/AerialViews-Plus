# Weekly upstream review

This is a separate, report-only monitor for [theothernt/AerialViews](https://github.com/theothernt/AerialViews),
not an update bot. The draft adds **no cron**. It does not depend on or share credentials with the existing 09:00 IST Automation Health Report.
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

The manual preview takes a full upstream baseline SHA and writes a job summary; it never
accesses the state environment. Once approved, the scheduled job reuses the existing
checksummed GitHub Contents compare-and-swap transport with a distinct file,
`upstream-comparison.json`. Use a separate owner-controlled **private** state repository, with
no workflows, so its token cannot write to either public main or the daily incident ledger.
No repository, token, environment, or variable was created for this draft.

The weekly job generates complete Markdown and stages its digest, run ID, and previous blob
SHA. It writes the summary, then uploads **only** the sanitized Markdown for every eligible scheduled comparison,
including a small no-change receipt. A run/attempt/fork-SHA header binds the bytes to the producer. The final step requires a successful upload and report artifact ID, unchanged state,
matching staged report bytes, and the same upstream head. It then stores the receipt and new SHA
atomically. A no-change run retains its short report but does not write state.
Incomplete evidence, failed render/upload, deleted branch, rate limit, missing/corrupt state,
or a conflict does not advance the cursor. If the report was retained but its checkpoint write
failed, the same named SHA range can appear again; a repeat is safer than skipping unseen changes.
Successfully advanced ranges are not reported again.

No new scheduled runs now. After activation, budget 4–5 runs/month, roughly 4–10 standard
runner minutes in a normal month, at most 20 minutes for five four-minute jobs. This is an
estimate, not a scheduled-run measurement. Each command is capped at 12 public GETs with
eight-second request timeouts and an 85-second request-start budget; a complete interval has
at most 400 commits and 299 net files. For a nonempty range there is one additional anonymous
metadata-only HTTPS Git fetch of depth `new commits + 2` with a 45-second timeout; no fork or
upstream checkout is created from that fetch. A shallow fork history may prove fewer matches. No paid AI APIs or other services are needed.
[Standard runners for public repos are free](https://docs.github.com/en/actions/concepts/billing-and-usage);
the small 14-day artifact is subject to the account's storage allowances. The state repo runs
no Actions jobs.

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

The checker verifies the pinned workflow ID and path, repository, event, branch, SHA and exact
attempt. Its attempt-scoped job must finish the trusted comparison, upload one bounded Markdown
artifact in the correct step window and, for changes, finish the durable cursor step *after* retention.
Its size and GitHub digest must match the archive. The scheduled report must also end in the
producer's content checksum; its headings, complete commit rows, fork-match totals and optional
collapsible table must agree. A cutoff after a genuine commit link cannot prove recovery.
These checks validate the trusted producer's output, not the truth of upstream commit subjects.
No-change means an equal range plus an explicit skipped cursor step, not just a green workflow.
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

1. Obtain independent Codex review and decide whether to merge. After merge, choose
   **Weekly Upstream Review → Run workflow** from protected main and enter the full upstream
   SHA you have reviewed. Or run the same preview locally from a trusted fork checkout:
   ~~~sh
   umask 077
   python3 -B -m scripts.upstream_monitor preview --base FULL_REVIEWED_UPSTREAM_SHA \
     --directory /path/to/new-preview
   ~~~
   Check the commit links and report; preview cannot advance any checkpoint.
2. For scheduled use, create a dedicated private GitHub repo under your existing account
   with default branch `main` and no workflows. Generate the bootstrap file **once**. It does
   two read-only public API GETs to verify and select the current upstream tip, so activation
   cannot open a historical backlog. Preview older ranges explicitly if you want that history:
   ~~~sh
   umask 077
   python3 -B -m scripts.upstream_monitor bootstrap \
     --directory /path/to/private-bootstrap
   ~~~
   Commit only `upstream-comparison.json` to that private repo. Preserve the namespace and
   numeric repository ID privately. This does not touch the existing incident storage.
3. Create a separate `upstream-monitor` environment on the public fork, restricted to
   protected main. Add `AVP_UPSTREAM_STATE_REPO`, `AVP_UPSTREAM_STATE_REPO_ID`,
   `AVP_UPSTREAM_STATE_NAMESPACE`, and `AVP_UPSTREAM_STATE_TOKEN`. Use an expiring fine-grained
   PAT scoped only to the new private state repo, with Contents read/write and Metadata read.
   Do not reuse the daily credential, add source-repo write permissions, or put secrets in inputs.
4. Only after explicit approval, add the following under the existing `on:` in a separate
   reviewed change and set repository variable `AVP_UPSTREAM_SCHEDULE_ENABLED=true` (exact lowercase).
   Target is Monday **10:05 IST**; GitHub can delay a scheduled run.
   ~~~yaml
     schedule:
       - cron: '35 4 * * 1'
   ~~~
   Check that the first scheduled run's real report and private receipt agree. If there are
   no new upstream commits, check that the no-change summary leaves the cursor untouched.
   Do not add email or pings. When the first real scheduled artifact and the matching checkpoint
   (or the no-change skip) have been independently checked, the owner may separately enroll the
   health row. From an existing read-only session (or a public GET), obtain the actual workflow ID:
   ~~~sh
   gh api repos/naveeneppalapally/AerialViews-Plus/actions/workflows/upstream-monitor.yml \
     --jq '{id, path, state}'
   ~~~
   Check `path == ".github/workflows/upstream-monitor.yml"` and `state == "active"`. Do not
   guess the ID before merge. Set the **repository** variable `AVP_UPSTREAM_HEALTH_ENROLLMENT`
   to `<that numeric ID>@YYYY-MM-DD` (the first approved Monday UTC, preferably the next one).
   Leave it empty until approved; use a new future Monday when re-enrolling, not an old date to
   backfill notifications. The existing `automation-health` environment uses its original
   Actions:read and Contents:read token, **not** the upstream writer or a new private token.
   Run the default read-only Automation Health Report mode to inspect the row before relying
   on it. No separate monitoring schedule or new delivery provider is needed.
   [GitHub workflow lookup and permissions](https://docs.github.com/en/rest/actions/workflows#get-a-workflow).
5. To stop upstream operations, set `AVP_UPSTREAM_SCHEDULE_ENABLED=false`, cancel any in-flight upstream job, and
   remove the upstream cron in a reviewed change. To stop watching only this workflow, clear
   `AVP_UPSTREAM_HEALTH_ENROLLMENT`. Neither action fabricates recovery or deletes any open
   incident. Leave the 09:00 IST job and its state unchanged.
   For missing/corrupt state, restore the newest verified private checkpoint from history;
   do not bootstrap to mask missing history. For a verified rewrite, branch change, or
   over-cap range, review the intervening changes manually before approving a new pinned
   branch or baseline, and preserve the previous private state as an audit copy.

**Budget:** Disabled, the integration makes no new Actions API calls and starts no runner.
After approval the weekly job is still capped at four minutes; one small 14-day artifact per
successful scheduled execution (including no changes). The existing daily job reads roughly
5 additional API responses on an ordinary complete observation (workflow, runs, jobs, artifact
metadata, ZIP); partial results and the existing daily API/runtime budgets still apply. Budget
an estimated 1–3 minutes/month extra *inside* existing daily jobs for normal API latency, not a
second daily workflow or a measured guarantee. Verify actual runner duration after activation.
Keep the private repository for the **upstream cursor** separate: a separate file in the daily
private repository would still grant its token repository-wide Contents:write. The existing
private **incident ledger** requires no new token, file or repository for the upstream incident row.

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

Future activation needs a separately reviewed change to the existing weekly job: stage the
development report and stable observation together, retain both, then advance their distinct
observed cursors in one private compare-and-swap. A new stable release must still be detected when
the development SHA did not change. Preserve the separate reviewed/integrated IDs, fail closed
on incomplete scans and never initialize over missing state. Do not reuse a development-only
“no change” receipt for a release change. No additional schedule, writer or live integration is
enabled by this planner.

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

**Activation boundary:** the development-only v1 scheduled proof and its single-file
artifact are intentionally unchanged. Do not enable the cron, set the flag, or enroll
until a separate approved migration binds both observed cursors and both retained
artifacts under a single private CAS, includes changed-release/same-development
and genuine no-change handling, and teaches the daily checker to require that evidence.
A manual stable artifact is neither a private cursor receipt nor a recovery signal.
