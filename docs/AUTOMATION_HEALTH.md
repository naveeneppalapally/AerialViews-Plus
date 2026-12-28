# AerialViews+ automation health

GitHub targets 09:00 IST (03:30 UTC) with a fallback at 09:07 IST (03:37 UTC). The scheduled job requires
`AVP_HEALTH_SCHEDULE_ENABLED=true` and writes incident history to private storage.
Email, delivery retries, the external heartbeat and Monday summaries have separate switches
that default to off. The schedule does not start phone monitoring or release operations.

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
| [Renovate](https://github.com/naveeneppalapally/AerialViews-Plus/blob/main/renovate.json) | [Hosted Gradle policy](DEPENDENCY_MAINTENANCE.md): NewPipe eligible daily, other proposals weekly; no automerge, three concurrent PRs maximum. Not an Actions job. | Recent hosted bot activity, Dec 17 02:36 IST. | Hosted execution logs not visible through the repository API. | No PR creation does not establish failure. Report separately if hosted status cannot be verified. |
| [Signed draft build](https://github.com/naveeneppalapally/AerialViews-Plus/actions/workflows/build.yml) | Owner-only main, manual. | [Dec 8 21:11](https://github.com/naveeneppalapally/AerialViews-Plus/actions/runs/48095481003). | [Dec 3 21:14](https://github.com/naveeneppalapally/AerialViews-Plus/actions/runs/47140573838), signer check step failed. | Owner-only review; no retry recommendation or artifact access. |
| [Release promotion](https://github.com/naveeneppalapally/AerialViews-Plus/actions/workflows/promote-release.yml) | Owner-only main, manual. | None observed. | None observed. | Owner-only review; idle is healthy by design, not an unattended operation. |

## What is ready now

- The default read-only job in `Automation Health Report` checks the pinned repository and owner, dispatches
  from trusted main only, and does not use `workflow_run`, `pull_request_target`, schedules or external recipients.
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
  A confirmed same-repository PR failure with no verified association is tracked by its exact run
  ID, not its branch or attempt number. The alert gives a verified run link and says the association
  is missing. If that same run later has a verified association, reuse its original generation and
  receipt rather than sending another alert. An unrelated PR success cannot clear it. The checker
  examines up to eight confirmed unlinked failures per workflow per report. It also verifies
  successful attempts for open run IDs in the bounded history, even behind newer runs. TV
  recoveries require valid JUnit evidence. A later failure after a verified recovery starts a
  new incident, while repeated failures during one incident share a receipt. An unlinked finding can
  leave active review after seven days without being labeled recovered. Older failures when the
  private checkpoint is first used are recorded without mailing the backlog. Main manual smoke is
  separate from PR smoke. A pending replacement or incomplete evidence cannot close an incident.
  The bounded weekly scan can review up to 20 verified scopes per workflow.
- Pagination/store sizes and HTTP retries are bounded. A confirmed failed run remains visible even
  when its details are unavailable. Verified retention expiry is displayed as HISTORICAL, not
  success, and does not block unrelated confirmed notices or checker heartbeats. A Termux artifact
  purged after the explicit seven-day retention is historical only with the exact attempt's
  successful build/upload evidence. TV expiry requires matching attempt metadata and an elapsed
  recorded expiry; disappearance without that proof is not inferred to be expiry. Current missing
  or invalid artifacts and API failures retain their strict checks. Termux prep uses the newest
  applicable main push or manual preparation, not the newest successful artifact. Recovery also
  requires a completed preparation job bound to that exact run, attempt and commit. Unbound job
  evidence is incomplete, not proof of a new failure or a recovery. The catalog check tracks the
  combined extractor, Python tests and
  catalog validation step independently of downstream jobs. If the CI job passes with that step
  missing or skipped, the report flags it for owner review and opens an incident. An earlier job
  failure that prevents validation does not open a second incident for the absent step. A failed
  combined step alone cannot identify which command failed.
  Renovate provides evidence of fresh bot creation only, not recent human updates or hosted health.
- APK statistics require valid nonempty per-release rows with matching aggregate and exclusion flags.
  An old `updatedAt` means the counts have not changed, not that the observation is stale: freshness
  comes from the exact completed observation step in the latest eligible scheduled attempt.
  A complete eligible history showing a missed scheduled slot after grace can open an incident
  even when it contains no current run ID. Stats and soak store the missed slot separately from
  run/attempt ordering. The alert uses the missed slot’s deadline to determine its age, so an
  old successful run cannot silence a newly missed check. Only a fresh verified scheduled run
  can clear the incident. A disabled or manual-only
  workflow is not missing, and when re-enablement was observed, pre-resumption slots cannot open
  a new absence. Changed cron/policies require review; no schedule was modified.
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
- The ledger saves per-scope incident generations, stale-evidence cursors and provider outcomes
  under a cross-process lock. Unknown evidence does not close incidents. A fresh failure after
  recovery gets a new ID. Older run/attempt evidence cannot clear a newer incident; an old
  recovery is discarded for delivery after recurrence. Legacy unscoped issues are preserved.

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

## If the 09:00 IST run is missing

The primary (09:00 IST) and fallback (09:07 IST) share a concurrency group and one daily
slot beginning at 03:30 UTC. GitHub can delay or drop either trigger. If the first run never
started or did not complete, the next cron runs the normal check, including the usual email
rules. A complete observation can contain real incidents. Neither cron backfills yesterday.

If the private checkpoint already shows a complete observation for this slot, a genuine
scheduled run checks two things independently:

- **Email:** Is there a never-attempted notice for an enabled provider, still actionable and
  eligible under the 18-hour batch limit? If so, take a fresh observation. This recovers a
  primary that saved the incident but crashed before writing its report or reserving SMTP.
  Only after the new report is complete and saved can the fallback reserve and send. It can
  include newly found failures; it suppresses stale failures and does not send a recovery for
  an unseen failure. A prior SMTP reservation is **not** proof that nothing was sent, even if
  the runner crashed before the receipt was saved. Never replay it automatically. This second
  observation does not retry rejected submissions, even if normal delivery retries are enabled.
- **Heartbeat:** Is the slot still eligible and unclaimed? If so, take a fresh observation
  before claiming and sending. A saved observation alone is not permission to ping. A manual
  catch-up cannot claim the scheduler heartbeat. Once claimed, neither cron tries that slot
  again. The fallback never starts a second grace period.

Either reason is enough for one fresh scan. With neither reason, the duplicate exits
without rescanning. An incident that starts after a settled check is then seen on the next
observation, not necessarily on the fallback. Email does not depend on a working heartbeat or
its cutoff. Incomplete evidence or an unusable private checkpoint prevents both deliveries.

Use **Automation Health Report → Run workflow** on protected main. The default `report`
remains read-only. Two explicit owner-only choices require the schedule switch and attempt 1.

- `catch-up` runs the normal monitor if this daily interval lacks a complete checkpoint.
  Normal email rules apply, but a manual run never sends or claims the scheduler heartbeat,
  even inside the grace window. Check revision, timestamp, completeness and outstanding incidents.
- `test-email` requires email enabled and a complete checkpoint in this interval. It uses
  the configured Gmail sender as the sole recipient, saves a test claim before submission,
  and never creates a synthetic incident. A failed or uncertain test also consumes the slot.
  Check the mailbox separately. SMTP acceptance alone does not confirm inbox delivery.

A fallback on GitHub cannot detect a total GitHub scheduler outage. Keep the independent
heartbeat on the primary target time if separately activated.

### Choosing the heartbeat deadline

**Keep the 09:00 IST logical slot and the fixed eight-hour grace. Advance the fallback to
09:07 IST (03:37 UTC), subject to owner approval before merging.** No new scheduled job
or provider setting is required. The previous fallback (10:47 IST) did not protect the cutoff
on Dec 21–28, 2026: eight primary dispatch delays had a median of 7h11m32s and a maximum
of 8h32m28s; eight fallback delays had a median of 7h08m27.5s and a maximum of 9h04m08s.
Seven primaries were created before cutoff; no old fallback was. Both Dec 28 executions
were late ([primary](https://github.com/naveeneppalapally/AerialViews-Plus/actions/runs/52290769419)
and [fallback](https://github.com/naveeneppalapally/AerialViews-Plus/actions/runs/52314055249)).
Applying those same historical dispatch delays to 09:07 projects seven of eight fallbacks
before the cutoff, not eight. This improves the opportunity to complete a timely observation,
not a guarantee of timing or independent protection against GitHub scheduler outages. The
closer triggers share one concurrency group; both can be delayed or dropped together.

Earlier historical evidence (actual times for the monitoring **step**, with the former fallback,
not run-creation timestamps):

| Date (2026) | Primary start → finish | Fallback |
|---|---|---|
| Dec 18 | [15:25:42 → 15:26:14](https://github.com/naveeneppalapally/AerialViews-Plus/actions/runs/50270816914) | — |
| Dec 19 | [15:00:10 → 15:00:34](https://github.com/naveeneppalapally/AerialViews-Plus/actions/runs/50470963261) | [16:17:49, duplicate skipped](https://github.com/naveeneppalapally/AerialViews-Plus/actions/runs/50478064982) |
| Dec 20 | [15:07:53 → 15:08:12](https://github.com/naveeneppalapally/AerialViews-Plus/actions/runs/50608544257) | [16:21:49, duplicate skipped](https://github.com/naveeneppalapally/AerialViews-Plus/actions/runs/50615656694) |

| Alternative | Consequence |
|---|---|
| 09:00 + six hours (15:00 IST) | Detects a missing monitor two hours sooner, but all three primaries **started** after cutoff. An armed provider would have missed all three slots without another timely receipt. |
| **09:00 + eight hours (17:00 IST)** | All three primaries finished before cutoff and both fallback steps started inside it. Costs two hours of detection time, not an extra job. Fits one daily UTC Cron check at Healthchecks.io. |
| Earlier primary, fixed afternoon deadline (e.g. 07:00 IST + eight hours → 15:00) | Could regain some detection time, but there is no timing evidence for a different cron. It would require new scheduler and provider settings and validation that both crons still refer to the same slot. |

Neither historical sample is a scheduling guarantee. The skipped fallbacks prove neither a fresh scan nor
a ping, and none of these run links proves provider receipt. The checker requires the time
**immediately before starting its POST** to be earlier than **17:00 IST / 11:30 UTC**. At or
after the cutoff it does not start the request. Healthchecks.io independently judges when it
**receives** the ping: a request started just before 17:00 can arrive late or never arrive.
Do not work around a missed slot with a late ping.

## Phase 5 execution flow

The owner can run the default manual report using disposable runner state. It cannot read the scheduled
job's credentials or send email or a ping. The daily job uses the same checker with a persistent
checkpoint. Neither job dispatches or retries other Actions jobs.
The checker excludes itself, the phone and live YouTube. The existing optional phone heartbeat
row observes public Actions results, not the actual phone's endpoint.

An enabled, trusted-main scheduled run:

1. Verifies the existing private checkpoint, then reads Actions evidence. Manual and scheduled
   jobs share one concurrency group. One standard Linux runner has a six-minute job cap. Evidence
   collection has a 125-request cap, 165-second budget, eight-second request timeout, bounded
   pages and ZIPs, and a bounded set of PR scopes.
2. Saves the observation to the private checkpoint. Under the same protected checkpoint snapshot,
   the ledger preflights all persisted evidence cursors before it permits any recovery. Incomplete
   API evidence or stale ordering in any scope prevents all incident closures, email and a green
   heartbeat for that observation. Definite new failures can still be recorded for later. A genuine
   scheduled absence with complete evidence is an incident, not a failure of the checker itself.
3. Writes a sanitized Actions summary. Optional Monday Markdown uses the same job and shows
   observed runs, successes, failures, cancellations, skips, new/resolved/open incidents,
   repeated failures, TV JUnit results, catalog and Termux health, and coverage limits. The weekly
   artifact contains public evidence and aggregate figures, not the ledger file or receipts.
   Weekly email is not wired.
4. If email is separately enabled, saves a reservation before one SMTP submission. A batch has
   up to eight transitions and there is at most one batch per provider per 18 hours. New incidents
   and recoveries use dynamic evidence; unchanged incidents and routine successes send nothing.
   A timeout after submission or a crash after reservation is uncertain and is never automatically
   resent. Only definite failed deliveries can be retried, with a separate opt-in and at most
   three attempts. A recovery is not sent for an unseen failure or a superseded incident. Enabling
   a provider does not backfill incidents recorded while that provider was off. If enabled SMTP
   cannot initialize, the checker warns without exposing settings. It continues the observation and
   checkpoint, and can send an independent heartbeat after verifying both. Email remains enabled
   for recording pending events, but no delivery is claimed until the adapter works and fresh
   evidence shows the event is still eligible. A test-email invocation still requires a valid adapter.
5. If heartbeat is separately enabled, claims the current daily slot and sends one empty success
   POST after the complete report and relevant private state are saved. HTTP 200 alone does not
   confirm a Healthchecks.io receipt. A report can find an unhealthy automation and still verify
   that the checker ran correctly. Email provider failure is shown separately and does not
   suppress a heartbeat when complete evidence and delivery status were durably saved. No
   success ping follows incomplete evidence, stale execution, a failed checkpoint or report
   write, or a crash before the POST. The external provider detects missed runs; there is no
   catch-up ping or same-slot retry. A missing/invalid URL, invalid switch, nonnumeric or
   unsupported interval/grace, or provider initialization failure disables **only** heartbeat
   for this run. A timeout or rejected acknowledgement leaves its durable claim consumed.
   Both cases produce a sanitized Actions warning: incidents and authorized email still work.
   A successful job conclusion is not a heartbeat receipt.

### Private checkpoint and budget

| Option | Decision |
|---|---|
| Actions runner disk, artifact or cache | Runner disk vanishes; public artifacts cannot hold private state; cache is evictable and not a durable source of truth. |
| Owner-managed private filesystem | Useful for local tests and maintenance. A persistent runner or always-on PC would add maintenance. |
| Object store/database | Viable if GitHub storage is unsuitable, but adds an account and infrastructure. None provisioned. |
| Dedicated private GitHub repository | Recommended: one checkpoint, durable across hosts, no new server or account. The narrowly scoped state token cannot write to public main. |

The initialized checkpoint is `incidents.json` on `main` of a separate private repository owned by
`naveeneppalapally`. Before **each** state operation the adapter verifies exact repository name,
numeric ID, private visibility and branch, and contacts only the fixed GitHub API host with no
redirects or proxy. A write compares the previous Git blob SHA, increments the checkpoint revision
and validates the response for the exact new blob. A SHA-256 checksum detects corruption; the
namespace and timestamps prevent accidental replacement/stale writes. Someone who controls the
private repo can still tamper with it. Do not make it public, allow another writer, or force-push.
Unavailable, corrupt, conflicting, oversized or unexpectedly missing state stops the check. It
does not fall back to runner disk or a new ledger. Only sanitized public workflow evidence and
delivery flags are stored, never raw artifacts, SMTP replies, recipients, credentials or ping URLs.

The live checkpoint compacts settled closed history after 30 days, or older than seven days
under pressure. Verified-scope unresolved incidents and outstanding deliveries are retained.
Unlinked runs that age out stay in historical review without a recovery; uncertain receipts
are still retained. Overflow (64 open incidents, 300 transition records, 960 KiB checkpoint)
requires owner review; the last
valid state is left intact. Private Git history remains as backup and can grow independently.
If needed, stop the timer, copy the most recent verified checkpoint byte-for-byte to another
owner-controlled private repo, update its ID and token, and keep any old mirror privately.
No code prunes Git history or resets unresolved incidents.

Expect roughly 1–3 runner minutes per daily run (planning estimate, not a production measurement),
plus a normally short duplicate check. A fallback that needs fresh evidence can take as long as a primary. Two six-minute job caps per day allow up to 372 scheduled runner minutes in a 31-day month.
[Standard public Actions runners are free](https://docs.github.com/en/actions/concepts/billing-and-usage).
The private state repo runs no jobs. Optional short-lived artifacts count against the account's
artifact allowance. Expected $0/month with an existing compatible SMTP account and the
[Healthchecks.io Hobbyist plan](https://healthchecks.io/pricing/); provider costs depend on
the owner's account.

### Owner setup and verification checklist

- [ ] Try the manual report in trusted
  main first; it does not exercise private storage or notifications.
- [ ] Create a dedicated **private** GitHub repo with default branch `main`, no workflows, no other
  writers, no public links. Using a trusted checkout on your private machine, initialize once:
  ```sh
  umask 077
  python3 -B -m scripts.automation_health_checkpoint --initialize-local /path/to/private/bootstrap
  ```
  Commit just the generated `incidents.json` to that private repo. Note the namespace and your
  private repo's numeric ID. Create an expiring fine-grained PAT scoped only to the private state
  repo with Contents read/write (and Metadata read). It does not need public source repo write
  access, Actions write, workflow, release, or signing permissions.
- [ ] Add a dedicated `automation-health` Actions environment on the public source repo, limited
  to protected `main`. Add the state secrets below there, not in code or general CI secrets.
  Delivery credentials are limited to the protected job. The default report and PR jobs have no access.
  A required human approval per scheduled job prevents unattended use; confirm the environment
  is limited to trusted main before relying on it.
- [ ] Set the repository variable `AVP_HEALTH_SCHEDULE_ENABLED=true` after the reviewed
  schedule reaches protected `main`. The manual trigger stays available.
  First check a scheduled checkpoint with email, delivery retries and heartbeat still disabled.
  Target is **09:00 IST / 03:30 UTC**, not guaranteed. [GitHub can delay or drop scheduled runs](https://docs.github.com/en/actions/how-tos/troubleshoot-workflows).
  If a job misses the grace window it can still report incidents, but it does not green-ping.
- [ ] Only if separately approved, configure SMTP for exactly one approved sender and one
  approved recipient (authenticated STARTTLS, port 587). Do not enable delivery retries without
  approval; this is separate from workflow retry, which is never implemented. Verify reception
  in an approved controlled test, or after a genuine incident occurs.
- [ ] Leave the independent heartbeat off until the checkpoint-only scheduled run has been
  verified. After separate owner approval, follow [the heartbeat runbook](#independent-heartbeat-owner-runbook).
- [ ] Optional: enable the Monday Markdown. No separate scheduled workflow or weekly email.

| Setting | Location | Purpose |
|---|---|---|
| `AVP_HEALTH_STATE_REPO`, `AVP_HEALTH_STATE_REPO_ID`, `AVP_HEALTH_STATE_NAMESPACE`, `AVP_HEALTH_STATE_TOKEN` | Environment secrets | Required even when all delivery is off. |
| `AVP_HEALTH_SCHEDULE_ENABLED` | Repository variable | Exact lowercase `true` and reviewed cron; otherwise off. |
| `AVP_HEALTH_EMAIL_ENABLED`, `AVP_HEALTH_EMAIL_RETRY_ENABLED` | Repository variables | Optional, separately off by default. |
| `AVP_HEALTH_SMTP_HOST`, `AVP_HEALTH_SMTP_FROM`, `AVP_HEALTH_SMTP_TO`, `AVP_HEALTH_SMTP_USER`, `AVP_HEALTH_SMTP_PASSWORD` | Environment secrets | Only for approved SMTP. |
| `AVP_HEALTH_HEARTBEAT_ENABLED`, `AVP_HEALTH_HEARTBEAT_INTERVAL_MINUTES`, `AVP_HEALTH_HEARTBEAT_GRACE_MINUTES` | Repository variables | Off by default. Proposed policy: interval 1440, grace 480 minutes (defaults and only supported values). Match the external Cron check below; changing a GitHub variable does not configure Healthchecks.io. |
| `AVP_HEALTH_HEARTBEAT_URL` | Environment secret | Optional approved separate check URL; keep UUID private. |
| `AVP_HEALTH_WEEKLY_ENABLED` | Repository variable | Optional Monday Markdown, off by default. |

### Independent heartbeat owner runbook

This check answers **“Did the GitHub monitor finish and save trustworthy observations?”**, not
“Are all workflows healthy?” The Vivo uses a different check and secret; do not point the two
systems at the same check. Leave this heartbeat, production check notifications and any live
rehearsal off until separately approved. No GitHub or Gmail activation steps are needed to test
the disposable Healthchecks check.

1. **Rehearse on a separate check first, only after approval.** In the
   [Healthchecks.io Hobbyist plan](https://healthchecks.io/pricing/) ($0, 20 checks, 100 retained
   events per check), create a clearly named `AVP GitHub heartbeat TEST` check. Under **Change
   Schedule**, choose **Cron**, `*/5 * * *`, **UTC**, **1 minute** grace. Under **Filtering Rules**
   choose **Only POST**, leave request-body content filtering off (the POST is empty), and set
   **Pinging a Paused Check** to ignore pings and stay paused. If email is approved, use
   [Integrations](https://healthchecks.io/docs/configuring_notifications/) to add only the owner's
   approved address and confirm only that method is **ON** for the test check. This is
   Healthchecks.io's own delivery; do not change GitHub's SMTP settings.
2. On the **test** check only, click **Ping Now!** and confirm one success in **Events** and **Up**
   in **Current Status**. Send nothing through the next scheduled five-minute mark and its grace.
   Confirm **Down** and one missed-run notification. Click **Ping Now!** once more for that check
   only, verify **Up** and the recovery notification privately, then **Pause** the test check.
   Do not use `/fail` to simulate absence or the production UUID to simulate a healthy run.
3. **Prepare production only after review and approval.** When Codex has separately verified the
   existing checkpoint-only run, create a different check named `AerialViews+ GitHub Automation`.
   Use **Change Schedule → Cron**, `30 3 * * *`, **UTC**, **8 hours** grace. Repeat the **Only POST**,
   no body filtering, and manual-resume options above. Attach only the approved notification
   method. [Cron uses wall-clock time](https://healthchecks.io/docs/): target
   **09:00 IST / 03:30 UTC**. Without a receipt by **17:00 IST / 11:30 UTC**, an armed check
   becomes eligible for a missed-run alert; notification delivery itself can be later. A delayed
   ping today must not shift tomorrow's deadline. Do not use a rolling 24-hour **Simple** schedule.
4. From that check's **How To Ping → uuid**, copy only the base HTTPS ping URL
   (`https://hc-ping.com/<uuid>`, no suffix, query or slug). In the source repository navigate to
   **Settings → Environments → automation-health → Environment secrets → Add secret**; name it
   `AVP_HEALTH_HEARTBEAT_URL`. Verify the environment only allows protected `main` before saving.
   Do not put the URL in a repository variable, issue, report, screenshot or shell history.
   No Healthchecks management API key is needed. Only when ready to activate, under
   **Settings → Secrets and variables → Actions → Variables** set
   `AVP_HEALTH_HEARTBEAT_ENABLED=true` **only after** checking interval `1440` and grace `480`
   on both sides (in GitHub, leave the numeric defaults unset or set those exact numbers).
   An old explicit grace such as `360` must be corrected before activation or the checker
   will warn and withhold the heartbeat. Leave the existing crons, state and SMTP settings alone.
5. **Supervise the first scheduled receipt.** Do not click **Ping Now!** on production. Check the
   next **Automation Health Report → Scheduled health and durable incident checkpoint** result and
   its summary, privately verify the new checkpoint, and look for exactly one successful **POST**
   in the production check's **Events**. Confirm status **Up** and that tomorrow's expected time
   remains **03:30 UTC**. A new or just-resumed check is unarmed until its first genuine success.
   If no ping has arrived by **17:00 IST** on that first day there may be no alert; investigate
   directly. **Up** is not proof that SMTP sent or that every observed workflow passed.
6. **Stop only this heartbeat:** in the production check choose **Pause**, set
   `AVP_HEALTH_HEARTBEAT_ENABLED=false` (or remove that variable), and verify **Paused**. If
   necessary cancel the active scheduled run; leave the daily schedule and GitHub email settings
   alone. With manual-resume selected, an in-flight POST cannot re-arm the paused check. For a
   suspected URL exposure leave the old check paused and coordinate a separately approved new
   UUID; do not change unrelated secrets. Before restarting, privately check the checkpoint and
   the service's events, use **Resume** and re-enable the variable only after approval, then
   supervise the next scheduled receipt again. Do not replay a missed slot.

The sender claims a slot once in private state before POSTing. A crash or timeout can leave a
claim without a received ping; the same slot is never retried, even after a runner restart. The
service will alert if the armed check has gone quiet and it can reach the recipient. Its own
outage, mail filtering or an unarmed check can prevent notification. The service's event history
is the delivery receipt; a bare HTTP response is not proof that a paused or misconfigured check
is **Up**. The heartbeat adds at most one empty HTTPS request and one checkpoint write per daily
run, with no added runner or job. With the existing standard public runner and the free plan
expected new operating cost is $0/month.

Offline regression from a trusted checkout (no accounts, notifications or provider requests):

```sh
python3 -B -m unittest discover -s scripts/tests -p 'test_automation_*.py' -v
```

### Emergency stop, recovery and troubleshooting

- **Stop:** set `AVP_HEALTH_SCHEDULE_ENABLED=false` or unset it and cancel any active Health
  Report job. Remove the cron in a reviewed change to stop triggers entirely. Turn off email,
  retries and heartbeat individually as needed. For planned downtime, after approval pause
  the separate external check so it does not alert; leave the Vivo and its reminder alone.
- **Back up/recover:** a checksum and compare-and-swap protect bytes and conflicting writes.
  They cannot tell if an older, internally valid backup was restored. That can recreate an
  accepted SMTP delivery. There is no absolute exactly-once SMTP guarantee.
  1. Disable scheduling, email, email retries, and the checker heartbeat; cancel active jobs.
  2. Preserve the current checkpoint, private Git history, and private commit IDs. Do not use
     the initializer or force-push.
  3. Independently identify the newest trustworthy snapshot in private history. Check the
     namespace, revision, last observation time, incident sequence and open generations
     against any newer exports or private commit history.
  4. Compare per-provider receipt history (accepted, failed, claimed or suppressed) across
     the candidates for each incident generation and event. Reconcile confirmed or uncertain
     submissions against trusted provider receipts privately. If any newer receipt is unaccounted
     for, leave live delivery off. Keep unresolved incidents; do not simply choose the backup
     with the fewest pending notices or assume an old pending flag means no email was sent.
  5. Restore the checked and reconciled copy with a normal commit. Export the just-restored
     file to a new owner-only directory. Compare it read-only against the independent trusted
     reference copy selected and verified in the preceding steps:
     ```sh
     python3 -B -m scripts.automation_health_checkpoint --verify-restore-local /path/to/private/restored \
       --trusted-reference /path/to/private/trusted-reference --namespace YOUR_NAMESPACE
     ```
     This checks the schema, namespace and exact contents without writing, sending or contacting
     a service. It cannot certify that the reference you chose was the newest.
  6. Keep delivery and heartbeat disabled while checking a clean observation. Resume live
     notifications only after the owner explicitly approves the reconciled state and the
     recipient/provider; re-enable retries only by a separate decision.
- **Uncertain email:** with the writer stopped, use a private copy of the current checkpoint.
  Inspect `payload.state.events` for the sequence/kind with `providers.email.claimed` and
  check the provider receipt privately. For example:
  ```sh
  python3 -B -m scripts.automation_health_checkpoint --reconcile-local /path/to/private/copy \
    --namespace YOUR_NAMESPACE --sequence 12 --event open --decision accepted
  ```
  Use `accepted` only if submission was confirmed; use `abandon` to suppress an unconfirmed
  delivery. This sends nothing. Verify the remote checkpoint still matches the original before
  committing your reconciled copy. The actual incident is preserved whichever choice you make.
- **Heartbeat warning but monitoring succeeded:** for a configuration warning, privately check
  the enable switch, secret scope, HTTPS UUID format and the two numeric settings. For an
  unavailable acknowledgement, inspect the provider's Events privately. Do not retry the same
  slot or assume email failed. After fixing configuration, supervise the next eligible scheduled
  receipt. Never publish the URL, UUID or provider response.
- **Incomplete job:** check the public summary and verified run links; privately verify state
  repo identity/visibility, token expiry, checkpoint integrity, SMTP credentials and heartbeat
  setup. API caps, ambiguous identities and unavailable current artifacts can preclude complete
  evidence. Do not paste secret URLs, SMTP replies, logs or checkpoint contents into public
  issues/artifacts.
  SMTP rejection or heartbeat provider downtime is not authorization to weaken safeguards.
- **Rollback:** disable first and preserve the latest private checkpoint. Revert the activation
  to remove cron, or revert Phase 5 via a reviewed change to return to Phase 4's manual report.
  The previous checker cannot interpret the private envelope. Do not repoint it to the live
  checkpoint or replace the private checkpoint with disposable state.

References: [GitHub workflow runs](https://docs.github.com/en/rest/actions/workflow-runs),
[artifact API](https://docs.github.com/en/rest/actions/artifacts),
[private Contents API and prior file SHA](https://docs.github.com/en/rest/repos/contents#create-or-update-file-contents),
and [Healthchecks.io acknowledgment semantics](https://healthchecks.io/docs/http_api/).

## Optional weekly upstream review

The default, manual-only upstream monitor adds no required schedule, external service or delivery.
After explicit owner approval it can be enrolled as a Monday 04:35 UTC + 24-hour check with
verified report and cursor-step evidence. Its failures and recoveries use this ledger. Once explicitly enrolled, incomplete
evidence uses normal fail-closed observation rules; a confirmed workflow failure in a complete observation
is not a failed monitor. For the two repository variables, operator
checklist, verification, cost and emergency stop, see [Weekly upstream review](UPSTREAM_MONITORING.md#integration-with-phase-45).
Manual issue triage is not a scheduled duty and never produces missing-run alerts.
