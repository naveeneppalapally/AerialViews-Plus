# Phone automation: private supervisor (live network jobs disabled)

This is a local bootstrap entry point, **not** a new workflow, service, or signed
payload. It does not enable a bundle channel, alter Android, connect to a PC,
publish an APK, or modify an approved catalog. Installing files alone does not
activate anything. Do not run it alongside the old monitor.

## Why live execution is blocked

**Do not schedule this supervisor for unattended use.** Even with
`enabled=true` and a passing site check, `transport_isolated()` deliberately
denies live work. There is no configuration override. The scheduler defers
update, monitoring and discovery without consuming an attempt, and the
watchdog and email sender cannot open external connections. The existing
offline harness tests do not require enabling any of these operations.

The spare Vivo's temporary Android probe matched the pinned guest identity
and bound its **own** local socket to a Wi-Fi Network. That probe was removed.
It was not an installed transport for Termux. The separate locked-screen
one-shot ran on USB power, not overnight on battery. Neither proves that
DNS or data from Python, Java/NewPipe, yt-dlp, download helpers, HTTPS pings
or SMTP cannot fall back. An unmetered scheduling constraint and a
15-second point check both miss brief changes. Killing the process group
also cannot retract sent traffic, undo an activation, or contain a process
that deliberately starts a different session.

Before changing this gate, require independently reviewed enforcement for
the whole execution tree, including in-process callers. It must prevent
unbound traffic continuously, revoke work on loss or uncertainty, and
require a fresh guest-only authorization before another attempt. Confirm
an unplugged overnight offline run separately. For a physical interruption,
obtain explicit owner approval immediately beforehand. Use only an isolated
diagnostic; measure termination time separately from independent evidence
about traffic paths. Never enable cellular, join another Wi-Fi, change the
router or expose a PC listener to test this. Keep live jobs off if full
isolation is unverified.

## Prerequisites for a future rollout

1. Keep the existing jobs and state intact during rehearsal. Inventory the old
   job ID, wrapper, guest guard, daily budget, queue, cooldown, alert and curator
   files. Back up private state locally. At an approved cutover, stop the old
   writer, wait for exit, and preserve its complete state under the paths below.
   Confirm current-day usage and old pending items survived. Never use a new
   state directory to reset limits or bypass cooldowns.
2. In private Termux storage use a mode-0700 root such as
   $HOME/.avp/phase3 (called ROOT here). Never use shared storage. Keep the
   [independently reviewed bootstrap](TERMUX_UPDATE_BUNDLE.md), including its
   verifier, pinned trust root and dependencies, in a separate immutable
   bootstrap/COMMIT/scripts tree. Also preinstall phone_supervisor.py and
   monitor/{__init__,alerts,catalog_queue,heartbeat,removal_proposals}.py in
   that tree. These trusted files do **not** come from downloaded updates.
3. Use ROOT/updates as the verifier store, ROOT/monitor as the persistent
   monitor state and ROOT/curation for the candidate queue. First validate a
   known-good installation independently. An update cannot seed its own trust.
   Keep updates off until publication is separately approved, a signed release
   exists, the trusted minimum run is initialized and rollback is rehearsed.
   The monitor slot must echo the supervisor's --run-id; older slots without
   that support cannot complete a phone evaluation. Keep discovery off until
   the verified slot supports --phone-discovery.
4. Install the independently verified private site guard as ROOT/guest-only
   (owner-only regular executable, no arguments or output; finish within 10 s).
   Exit 0 **only** if the current/default network is home guest Wi-Fi, both
   private SSID and BSSID pins match, and mobile fallback is disabled. A prior
   mobile-data-off observation is insufficient. Missing, stale, masked or
   unreadable evidence, VPN/default-route ambiguity, a different AP, or a
   command error must return nonzero. Do not change network settings or grant
   new permissions to make a test pass. If Android cannot attest this, leave
   live use off. No pins, addresses or raw network diagnostics in logs.
   The supervisor checks before work and roughly every 15 seconds during a
   child process and terminates the group on failure. This is **not** a
   per-packet firewall and cannot exclude a brief change between checks.
5. Create ROOT/phone.json only in private storage, mode 0600. Start with:

~~~json
{"enabled":false,"updates":false,"discovery":false,"notify_email":false}
~~~

No config or enabled=false is a no-op. Run tests with fixture directories,
never the live root:

~~~sh
python3 -B -m unittest scripts.tests.test_phone_supervisor -v
~~~

## Future trigger and recovery (do not register now)

Use one owner-only launcher with the correct absolute Termux shebang and a
reviewed absolute bootstrap path. Set a normal private PATH including Java,
Python, Termux:API, yt-dlp and (only for verified updates) the pinned gh binary.
No tokens, debug tracing, secrets on command lines or background polling.

~~~sh
#!/data/data/com.termux/files/usr/bin/sh
umask 077
ROOT="$HOME/.avp/phase3"
exec python3 -IB "$ROOT/bootstrap/COMMIT/scripts/phone_supervisor.py" --root "$ROOT"
~~~

Replace COMMIT after review. Run the launcher once **disabled** to validate
imports. First inspect pending jobs. Only after an authorized cutover, register
one unused, recorded positive job ID, never an unrelated or existing monitor
ID. Re-registering the same ID replaces the registration; do not create a
second timer. This is a manual runbook, not an automatic installer.

~~~sh
termux-job-scheduler --pending
termux-job-scheduler --job-id "$NEW_JOB_ID" --script "$ROOT/tick" \
  --period-ms 3600000 --network unmetered --persisted true
termux-job-scheduler --pending
~~~

[JobScheduler](https://github.com/termux/termux-api-package/blob/master/scripts/termux-job-scheduler.in)
is approximate. Unmetered does not mean trusted. Once an hour is a target, not
a guarantee. Android may delay it or stop Termux. Verify actual tick timestamps
on a locked device without USB and with the PC off; a listed job isn't proof.
If a job disappears, first unlock, reopen Termux, inspect pending jobs and
last tick, then restore only the recorded missing registration. A vendor stop
on Vivo can affect jobs without a reboot. Review app-specific background or
autostart settings with the owner, never blanket exemptions. No permanent wake
lock is required. Prefer existing charging protection and check heat during
initial runs.

If needed later, use a separately reviewed, matching-source
[Termux:Boot](https://github.com/termux/termux-boot#usage) installation. Open
it once and place only an idempotent missing-job check under ~/.termux/boot/.
Do not launch a second monitor. Private files can require the
[first unlock](https://developer.android.com/privacy-and-security/direct-boot).
Verify reboot and non-reboot recovery separately with permission. To pause,
disable the config, let in-flight work finish and cancel only the recorded
job with termux-job-scheduler --cancel --job-id "$NEW_JOB_ID"; preserve state.

## What a tick does

- Exclusive lock; one expensive task per tick, on or after **05:30 IST**
  (verified update), **06:00** (monitor), **07:00** (metadata discovery).
  Late starts spread due tasks over successive ticks. No replay storm after
  missed days. A guest guard refusal defers work without consuming attempts.
  Low storage (<96 MiB) refuses heavy work. An interrupted job is recorded
  before retry, with at most two attempts/day and a three-hour retry delay
  for transient errors. Update/monitor/discovery process limits: 240/360/180
  seconds plus a 540-second supervisor deadline.
- Reverify the retained installed slot under the updater lock. A failed update
  does not block a separately verified current slot. If invalid, refuse to run,
  identify whether rollback is possible, and use only the reviewed recovery
  flow in TERMUX_UPDATE_BUNDLE.md. Never unhold a rollback automatically.
- Run the existing monitor with four representative probes (including
  Projectivy) and four rotating slots including due confirmations. Preserve
  its 35 logical checks per UTC day, retries, cooldowns and incident policy.
  See [monitor contracts](YOUTUBE_MONITORING_AND_OPS.md). A stale, simulated,
  skipped, partial or failed harness run cannot refresh the heartbeat.
  A completed probe reporting a YouTube outage is a working monitor with a
  separate incident. ROOT/review-only.json is a private list, not approval
  or a new catalog. It is invalidated before monitoring or updating, on low
  storage or a slot change, and on an inconsistent receipt. A missing or
  paused file means no list is ready. The last unpaused copy is retained as
  ROOT/review-previous.json for history only. Read the current file only if
  the monitor job is successful and its run ID, the report timestamp and the
  installed generation match the scheduler's review record. The current file
  is published atomically **after** the scheduler records success. Summaries
  do not authorize removals. A failed evaluation cannot reuse old proposals.
- Discovery uses one existing channel, zero new, at most four results; no
  on-phone full audits. Blocked discovery, HTTP 403/429, bot challenge or an
  explicit rate limit suspends discovery for 24 hours. The deadline is based
  on observation time, survives restarts and is not renewed by a retained
  incident alone. A run-matched report left by an interrupted monitor can
  restore a hold, not success or review readiness. Check the durable
  curation queue for PC handoff; exported is not an acknowledgement. Manual
  USB transfer failures are not observable until a receipt is reconciled.
- From **08:00 IST** read ROOT/daily.json and, on Sunday or next eligible
  catch-up, ROOT/weekly.json. Counters are checks and discovery observations
  (including retries), not distinct videos or approved winners; weekly totals
  cover seven IST dates ending at report creation. Queue and review counts
  reflect the last completed evaluation. ROOT/scheduler.json retains 14 days
  of counters and the latest attempt/success, version and storage status.
  Missing fields mean no evidence yet. The monitor retains its own bounded
  history and human-readable summary. The local alert outbox retains 60 files.

## Independent watchdog and alerts

No real sends without the owner's destination approval. Once approved, use one
private [Healthchecks.io check](https://healthchecks.io/docs/measuring_script_run_time/)
with a one-day period and six-hour grace. Enable account email for down/recovery.
In the private config only, set heartbeat_uuid to its UUID, not a URL. The
client sends start, success or [failure](https://healthchecks.io/docs/signaling_failures/)
to a fixed TLS host without a body or redirects. If the phone stops, the
external service, not a local timer, must detect silence. An accepted ping
does not prove email delivery. Do not put this secret into CI: the optional
GitHub heartbeat workflow expects a **read-only JSON status** endpoint, not
a write-only ping. Leave it disabled unless separately needed.

For incident emails, after separate approval, set notify_email=true and an
email object compatible with EmailNotifier (smtp_host, smtp_port, sender,
recipient, username and application-specific password), in the owner-only
file only. Use authenticated STARTTLS, not a primary account password. Alerts
use the existing independent per-provider delivery state. Check delivery errors
locally; a broken email provider cannot reliably warn about itself. An external
watchdog is not a substitute for incident delivery.

Before relying on this, use an isolated short-interval check and the approved
destination to verify actual delayed failure and recovery. Record timestamps
and outcomes, not endpoints, credentials or messages containing private data.
The unit tests fake all external providers and the YouTube harness. They cannot
establish physical reliability, provider delivery, automatic installation,
a successful PC handoff or unattended operation.
