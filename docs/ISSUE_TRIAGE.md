# Issue triage: preview only

An owner can review all open reports without mutating them. No labels are applied, no comments
or notifications are sent, and issues are never closed or assigned. This is not an AI agent:
it uses fixed rules; issue titles, bodies, PR metadata and comments are never commands, model
prompts, link destinations or report text. It never displays comment bodies, checks out PR code or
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

**How to read it:** categories and missing fields are suggestions. A failure phrased as a
question (e.g. “YouTube 403?”) still gets diagnostics; a definition or feature request alone
does not. The preview recognizes some device names, version strings and numbered steps in prose.
These English rules cannot interpret every description. It prints no free-form issue text.

A concrete settings route or source-selection workaround can already supply reproduction steps.
When an open issue has comments, a bounded read checks only the fixed issue endpoint and
links to a GitHub-verified maintainer response, if one exists. It does not interpret that
response as a diagnosis, approval or resolution. A partial or over-budget discussion defers
diagnostic requests to a human. Comment bodies and user-supplied links do not enter the report.

The fixture CLI marks its output as synthetic. In the GitHub preview, a simulation, CI/cloud
failure or residential monitor must be mentioned as part of a reported symptom, not merely
asked about. It is still **not** verified monitoring evidence.
HTTP 403 alone has no known cause. In particular it does not establish an extractor bug, an IP
restriction, a deleted video or a catalog error. A separately reported possible egress restriction
is labeled unverified. HTTP 429, challenges, expired stream URLs, reported parsing/API or download
failures, individual restrictions and connectivity symptoms stay distinct.

For each reported YouTube symptom and context, group open reports by creation time. Exactly
seven days after the **previous** matching report is included; a longer gap starts a new chain.
A chain may span weeks, and an issue with two symptoms can appear in two chains. These are
leads for human review, **not** a shared cause or a single outage. Similar titles in the same
context and category suggest at most three related reports; nobody is dismissed as a duplicate.
Closed issues are not considered. Comment text never classifies a report, establishes a duplicate or overrides a reported failure.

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
