# AerialViews+ automation health (Phase 4, report-only)

This is separate from the spare Vivo, draft PR #15, and release operations. Nothing in this change
enables a timer, rerun, external heartbeat, issue, publication, or notification. Report findings are
not an instruction to rerun a privileged workflow.

## Audit baseline

Read-only snapshot: 17 December 2026 IST, protected public `main` at
`925b501ff9691d0afc124b9dd8f35322756b1da7`. GitHub reported deletion/non-fast-forward restrictions,
pull-request review and required checks on that branch. No rules were changed. At that point the
production Termux opt-in was not observed as enabled. Times in this table are IST; “none observed”
does not mean a run never happened. Past run attempts can be superseded by a later attempt of the
same run, hence the selected examples distinguish failed attempts from failed latest results.

| Automation | Trigger and expected cadence | Latest observed success / evidence | Last failure in the sampled history | Existing recovery and gap |
|---|---|---|---|---|
| [CI](https://github.com/naveeneppalapally/AerialViews-Plus/actions/workflows/ci.yml) and dynamic catalog validation | Push to main; configured PR bases; manual. Event-driven, not a timer. | [Main Dec 17 02:53](https://github.com/naveeneppalapally/AerialViews-Plus/actions/runs/49906670408), including catalog step; [PR Dec 17 12:35](https://github.com/naveeneppalapally/AerialViews-Plus/actions/runs/49996825008). | [Dec 12 16:20](https://github.com/naveeneppalapally/AerialViews-Plus/actions/runs/48964754392), Python post-setup step, cause not verified. [Dec 17 02:36 run, first attempt](https://github.com/naveeneppalapally/AerialViews-Plus/actions/runs/49904742135/attempts/1) had a read-only-confirmed dependency-repository HTTP 429 in the Gradle stage and later passed on the same commit. | PR recovery requires the same verified PR and complete evidence. Catalog status comes from its required step; manual retry advice only. |
| [TV Smoke](https://github.com/naveeneppalapally/AerialViews-Plus/actions/workflows/tv-smoke.yml) | Relevant PR paths or manual, no calendar expectation. | [Dec 17 02:42](https://github.com/naveeneppalapally/AerialViews-Plus/actions/runs/49904741934); accepted checksum and JUnit, then 93 executed and 0 skipped. This is evidence, not a configured count. | [Dec 13 00:29](https://github.com/naveeneppalapally/AerialViews-Plus/actions/runs/49012461790), deterministic suite step failed; no more specific conclusion inferred. | Existing verifier already guards discovery and representative suites. Bind retained XML to the exact job attempt and surface stale, missing, corrupt, or expired evidence. |
| [TV Playback Soak](https://github.com/naveeneppalapally/AerialViews-Plus/actions/workflows/tv-soak.yml) | Sunday 09:30 IST or manual; weekly window allows 24h scheduling grace. | No run observed. The workflow reached main Dec 13 after that Sunday's slot, so the first expected slot is Dec 20 09:30. | None observed. | Manual retry only; require actual soak JUnit and execution when available. It has a distinct artifact and required class. |
| [APK download statistics](https://github.com/naveeneppalapally/AerialViews-Plus/actions/workflows/apk-downloads.yml) | Scheduled every six hours (15 minutes after the hour in UTC); release events, selected pushes or manual. Observation allowed up to twelve hours old. | [Dec 17 11:15](https://github.com/naveeneppalapally/AerialViews-Plus/actions/runs/49986177630), matching computation and persistence steps; valid stats contained 1,044 downloads. | None observed in returned failure samples. | Writer preserves history on fetch failure and skips commits for unchanged totals. Check the successful observation step for freshness, and check the stored file independently. |
| [Termux preparation](https://github.com/naveeneppalapally/AerialViews-Plus/actions/workflows/termux-update-bundle.yml) | Reusable from eligible CI pushes and restricted manual build; no regular cadence. | [Main CI preparation Dec 17 02:53](https://github.com/naveeneppalapally/AerialViews-Plus/actions/runs/49906670408), offline step, attempt-specific checked metadata. | None observed in sampled build failures. | Compare eligible main pushes and manual builds by creation time. Skipped publication is not an outage; validate preparation only. |
| [Optional phone heartbeat](https://github.com/naveeneppalapally/AerialViews-Plus/actions/workflows/monitor-heartbeat.yml) | Daily 15:45 IST or manual, optional status URL gate. | Latest [scheduled Dec 17 01:26](https://github.com/naveeneppalapally/AerialViews-Plus/actions/runs/49890630107) deliberately skipped; not live evidence. | None observed. | No missing-expected alert inferred when optional configuration is unknown or disabled. This checker does not send a phone heartbeat or read a heartbeat URL. |
| [Renovate](https://github.com/naveeneppalapally/AerialViews-Plus/blob/main/renovate.json) | Hosted bot configuration, weekly update window, Gradle managers, automerge off and at most three concurrent PRs. Not an Actions job. | Recent hosted bot activity, Dec 17 02:36 IST. | Hosted execution logs not visible through the repository API. | No PR creation does not establish failure. Report separately if hosted status cannot be verified. |
| [Signed draft build](https://github.com/naveeneppalapally/AerialViews-Plus/actions/workflows/build.yml) | Owner-only main, manual. | [Dec 8 21:11](https://github.com/naveeneppalapally/AerialViews-Plus/actions/runs/48095481003). | [Dec 3 21:14](https://github.com/naveeneppalapally/AerialViews-Plus/actions/runs/47140573838), signer check step failed. | Owner-only review; no retry recommendation or artifact access. |
| [Release promotion](https://github.com/naveeneppalapally/AerialViews-Plus/actions/workflows/promote-release.yml) | Owner-only main, manual. | None observed. | None observed. | Owner-only review; idle is healthy by design, not an unattended operation. |

## What is ready now

- `Automation Health Report (manual)` checks the pinned repository and owner, dispatches from trusted
  main only, and does not use `workflow_run`, `pull_request_target`, schedules or external recipients.
  It is intentionally not dispatchable from this draft. Existing PR CI exercises the checker’s tests.
- Permissions on only the report job: `actions: read` for runs, attempts, jobs and narrowly selected
  TV artifacts, and `contents: read` for checkout and the public stats file. GitHub job token is
  step-scoped, checkout does not persist it, action revisions are commit-pinned. No `actions: write`,
  `contents: write`, issue, signing, or release grants. If optional Renovate API read is unavailable,
  no additional permission is requested and no outage is inferred.
- Fixed repository allowlist and numeric links; no shell interpolation or execution of Actions
  metadata. Text logs are considered only for the exact eligible failed non-release job. Raw logs,
  headers, actual branch names, screenshots and artifact excerpts are not printed or published.
  Trusted API redirect hands off to bounded HTTPS artifact storage without forwarding the token. Only
  the matching TV run’s size- and digest-verified ZIP is opened, and only bounded JUnit XML members
  are read from it. ZIP paths, duplicate members, compression, XML entities, declared counts and
  required/excluded executed classes are checked. TV smoke and soak require exact run, SHA,
  attempt-scoped job and artifact creation during that job's execution window. Fixed-name artifacts
  are not usable when stale or ambiguous. While a replacement is queued, the checker verifies
  the last completed smoke run's JUnit evidence before treating an earlier failure as resolved.
  Each weekly soak has until Monday 09:30 IST, even if the previous run started late.
  An attempt number greater than one does not itself prove
  a previous failure. Neither APKs nor Termux payloads are downloaded.
- PR CI and TV smoke incidents are keyed by workflow plus an unambiguous same-repository PR number.
  Verify both repository IDs and the run's exact head association; a branch name alone is not identity.
  Unlinked historical runs may still show failed or passed evidence, without opening or closing a
  PR-specific incident. Main manual smoke is a separate scope from PR smoke. A pending replacement,
  failed fetch, or incomplete history cannot close a scoped incident. A pending run after a
  successful run does not reopen an older failure. GitHub may drop closed PR
  associations or expose a newer head SHA on older runs. The bounded weekly scan can review up to
  20 verified scopes per workflow; if the cap is reached, it does not claim recovery.
- Pagination/store sizes and HTTP retries are bounded. A confirmed failed run remains visible even
  when its details are unavailable. An expired artifact is unavailable, distinct from a current
  missing one. Trusted workflow cron must match its review policy before schedule absence is an
  incident. Termux prep considers the newest applicable main push or manual preparation, not the
  newest successful artifact. The catalog check tracks the combined extractor, Python tests and
  catalog validation step independently of downstream jobs. If the CI job passes with that step
  missing or skipped, the report flags it for owner review and opens an incident. An earlier job
  failure that prevents validation does not open a second incident for the absent step. A failed
  combined step alone cannot identify which command failed.
  Renovate provides evidence of fresh bot creation only, not recent human updates or hosted health.
- APK statistics require valid nonempty per-release rows with matching aggregate and exclusion flags.
  An old `updatedAt` means the counts have not changed, not that the observation is stale: freshness
  comes from the exact completed observation step in the latest eligible scheduled attempt. Changed
  cron/policies require explicit review; no timer, stats file or schedule was modified.
- The checker uses log lines strictly inside a single failed step's time window. Cleanup failures,
  ambiguous steps and lines on shared boundary seconds cannot establish a cause or justify a retry.
- Retry judgement is advisory and read-only. A known dependency-repository 429, a clear dependency
  connection failure or recognizable runner/emulator startup failure can warrant **one manual retry**
  after a 15-minute wait or provider recovery, only on an eligible unprivileged path. Assertion,
  playback, compilation, catalog, signing and ambiguous failures do not qualify. Rerun allowance is
  exhausted after the first additional attempt. On main pushes that can have publication jobs, use
  only a separately reviewed unprivileged manual CI run; never advise rerunning protected jobs.
  No automatic retry, API write or scheduled retry was implemented. Seeing attempt 2 is not evidence
  that a retry was automatic.
- Local report and incident state use a private Linux directory. The JSON ledger atomically saves
  stable incident generations, transitions and per-provider outcome under a cross-process lock.
  Duplicate observations do not re-open incidents. Failed delivery remains pending and only the
  failed provider can retry; recovery queues behind that provider's pending open. Unknown evidence
  doesn't close incidents, and fresh failures after recovery get new IDs. The ledger will not use
  older run/attempt evidence to resolve recurrence; a queued recovery for a superseded generation
  is not delivered. Existing unscoped PR/smoke incidents stay open for manual review. The fake-only
  hook uses the existing alert message type; ambiguous real acknowledgements would require an
  idempotent provider or manual reconciliation.

### Development dry run and actual example

```sh
# Use read-only GitHub authentication supplied privately; do not paste a token in a command or log.
umask 077
python3 -B -m scripts.automation_health --live \
  --state-dir /path/to/private/checker-state --output-dir /path/to/private/report
python3 -m unittest discover -s scripts/tests -p test_automation_health.py -v
```

In the initial review follow-up dry run, main CI, verified PR CI, catalog, Termux preparation and
download statistics passed their checks. TV smoke artifacts for two actual runs showed 93 executed,
zero failures and zero skips each; two historical unlinked workflow failures remained visible and
were not reported as recovered. The first weekly soak was not yet due. Fresh Renovate creation was
observed, with no hosted execution status. The checker made no reruns or notifications.
Both JSON and Markdown use live numeric evidence links and IST rather than illustrative totals.

## Activation decisions still with the owner

1. Review code and draft CI. A manual report can be dispatched on trusted main only after review
   and merge by the owner. Do not add a schedule for the initial deployment.
2. The draft workflow’s private temp state is **disposable** and not uploaded. Durable incident
   deduplication already works with a dedicated owner-controlled local state directory across
   fresh processes/runners when the same trusted checkpoint is carried to them. For unattended
   runners first choose a durable private volume/checkpoint with a verified writer; don’t use
   cache as the only copy and don’t load arbitrary artifacts from another run or allow a token to
   update main. Retain the owner’s trusted state outside short-lived report artifacts.
3. Approve a provider/recipient separately, then rehearse fake delivery failures and recovery.
   No runtime switch exposes real delivery in this PR. Require per-provider deduplication or
   explicit ambiguous-result reconciliation before enabling live alerts.
4. Independent checker availability is a future, **separate** Healthchecks.io check, not the
   existing phone check. Choose the agreed interval (e.g. daily with 6h grace to allow delayed
   GitHub schedules), hold the private ping URL in a dedicated owner-managed secret, and send a
   success ping only **after** a complete report with meaningful evidence is durably recorded.
   The report currently records eligibility only and never contacts a heartbeat service. Unknown
   required GitHub evidence means no success ping; confirmed underlying automation failure is a
   separate incident, not evidence the checker silently stopped. In an isolated check, intentionally
   miss one deadline after approved integration, confirm one alert, run a healthy test and confirm
   one recovery. No diagnosis from an unconfigured endpoint or one unverified ping.
5. Confirm budget before activation. This public repository's proposed report uses one standard
   Linux runner (max 6 minutes per manual use, typically bounded REST/ZIP reads), a small 7-day
   sanitized report artifact, and zero recurring minutes by default. Standard public GitHub
   runner usage is [free under current GitHub guidance](https://docs.github.com/en/actions/concepts/billing-and-usage);
   artifact storage is distinct and should stay small. Check [Healthchecks.io plans](https://healthchecks.io/pricing/)
   if approval is later requested; no account or paid service was added.

References: [GitHub Actions workflow-run API](https://docs.github.com/en/rest/actions/workflow-runs)
and [artifact API + redirect authorization](https://docs.github.com/en/rest/actions/artifacts).
