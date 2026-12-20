# Issue triage: preview only

An owner can review all open reports without mutating them. No labels are applied, no comments
or notifications are sent, and issues are never closed or assigned. This is not an AI agent:
it uses fixed rules; issue titles, bodies, PR metadata and comments are never commands, model
prompts, link destinations or report text. It never reads comments, checks out PR code or
uses an issue-supplied URL. Output contains only validated issue links/numbers and fixed wording.
Access to the report does not require access to a private incident ledger.

**Try it offline:** use an empty array to see the healthy/no-issues case or run the offline cases.

```sh
printf '[]' > /tmp/avp-empty-issues.json
python3 -B -m scripts.issue_triage --fixture /tmp/avp-empty-issues.json
python3 -B -m unittest discover -s scripts/tests -p test_issue_triage.py -v
```

**Read-only open-issue preview:** from a trusted checkout, run
`python3 -B -m scripts.issue_triage --live`. No token is needed for this public repository within
anonymous API quotas. After review and merge only, the owner can manually dispatch **Issue triage
preview** on protected main for a job summary; no cron, issue event, write token, app, environment
secret, artifact, persistent state or APK change is needed. Normal recurring use: zero runner
minutes and $0 additional monthly cost. Each optional dispatch is capped at three Linux runner
minutes; the reader has a 60-second, ten-request budget and two MiB per API response.

**How to read it:** suggested categories and missing fields are heuristic. Device model,
Android/app version and reproduction steps are requested only where relevant. Ordinary English
keywords may miss other languages or mistake a feature discussion for a bug. Nearby extraction
reports with the same 403, 429, challenge or extraction-error symptom within seven days are
grouped for human investigation, **not** declared one outage. Similar, sufficiently specific
titles in the same category suggest at most three related open issues; the owner must verify.
Closed issues and comments are not considered. No one is dismissed as a duplicate.

**Completeness/no duplication:** two matching, paginated reads (up to four pages of 50 each,
including PR rows) are required. PRs and the verified Renovate bot’s [Dependency Dashboard #12](https://github.com/naveeneppalapally/AerialViews-Plus/issues/12) are
excluded. A matching title alone cannot hide a report. If the budget or page cap
is hit before the end, GitHub is unavailable, data is malformed, or the two snapshots disagree,
the command exits nonzero with **no recommendations**. Try later; there is no automatic retry
of the workflow. The reader can retry a transient GET within its existing budget. GitHub does
not provide a transaction: an issue can change just after either read. No prior run's report is
read or re-used. The same snapshot gives the same report, so concurrent or repeated previews
cannot send duplicate messages; the workflow also serializes owner dispatches.

**Integration contract (not enabled):** the existing [Phase 4/5 checker](AUTOMATION_HEALTH.md)
continues to own incident state and delivery; never send triage notifications separately.
While manual-only, no run/empty open issues is not an outage. If the owner later approves a
schedule, enroll it in that checker only after recording the workflow's verified numeric ID,
expected cadence, activation time and grace. Use trusted main, matching run SHA/attempt,
successful completed preview step and finish time as last-success evidence. Classify a confirmed
failed workflow separately from an unavailable API, partial scan or missing report; never use
incomplete, stale, skipped or pending runs to clear an incident. Only after the due time plus
grace may complete empty **run history** count as a missed execution. Use the existing durable
incident key and notification receipts to deduplicate; recover only on a newer verified complete
scheduled report. Manual previews must not mask missed schedules. No live enrollment, email,
heartbeat or production storage changes are included in this PR.
