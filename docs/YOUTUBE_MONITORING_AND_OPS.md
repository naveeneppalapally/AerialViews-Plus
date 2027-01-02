# AerialViews+ Phase 2: Testing, Residential YouTube Health Monitoring & Catalog Maintenance

This guide documents the Phase 2 architecture, deterministic test suite, residential YouTube health monitoring system, rolling catalog validation queue, safe removal policy, low-noise alerting, and rollback procedures for **AerialViews+**.

---

## 1. Phase 2 Architecture Overview

Phase 2 splits verification and maintenance across four focused layers so Android TV playback regressions and upstream YouTube breakage are caught without burning paid server budgets or weakening release protections:

1. **Deterministic Playback & Projectivy Test Suite (PR #5 / PR #6):**
   - `LocalRangeMediaServer` + tiny deterministic H.264/VP9/AAC emulator fixtures (`app/src/androidTest/assets/fixture-*.mp4/.webm/.m4a`) test real ExoPlayer frame rendering, advancing positions, segment seek boundaries, quality/codec selection, HTTP `403`/`404`/`429`/`5xx`/truncated/corrupt faults, lifecycle cleanup, soak stability, and Projectivy `1:1` / `4:1` / `8:1` source mixing + retry-policy fallback/recovery completely offline on GitHub Actions KVM emulators.
   - `scripts/verify_connected_test_results.py` audits connected-test JUnit XML outputs in `tv-smoke.yml` to guard against empty or overly narrow test discovery (requiring representative playback and Projectivy classes while verifying live-network/soak/reboot exclusions without hardcoding total test counts).
   - `YouTubeRecoveryPolicy`, `YouTubeThrottling`, `CuratedRepository.invalidatePlayback`, and `ScreenController` recovery logic prevent infinite retries on dead videos, preserve mixed sources during temporary YouTube outages, and show a dimmed, shifted OLED-safe unavailable notice with conservative backoff recovery in YouTube-only mode.
2. **Shared Application-Equivalent Core (`:youtube-core`, PR #7):**
   - Pure Kotlin/JVM library shared by both the Android app (`NewPipeHelper`) and the standalone JVM monitoring harness (`:yt-health-harness`), reusing pinned `NewPipeExtractor` (`v0.27.1`), `YouTubeOkHttpDownloader`, `YouTubeRequestConfig` (strict ID/URL parser & playback headers/timeouts), `YouTubeStreamSelectionCore` (single canonical quality/codec/HDR/bitrate/aspect-ratio/manifest/fallback selection engine parameterized by `DevicePlaybackProfile` and `PlaybackSurface`), and `YouTubeFailureClassifier`.
   - **Surface Profiles & Stream Probes:** `PlaybackSurface.SCREENSAVER` (`preferManifests=true`, matching `CuratedRepository.extractStreams`) probes adaptive DASH MPD manifests (`dash_mpd_manifest`) first when available and falls back to direct or HLS streams. `PlaybackSurface.PROJECTIVY` (`preferManifests=false`, matching `YouTubeSourceRepository`) selects direct video-only (`direct_video_only_url`) + separate AAC audio or progressive streams (`direct_progressive_url`) so container headers (`ftyp`/`styp`/`sidx`/`moov`/`moof` or WebM EBML) are range-probed directly. Every daily run checks both profiles (`normal_1080p`/`uhd_4k`/`hdr_candidate` on `screensaver`, `projectivy_direct_1080p` on `projectivy`); rolling batches default to `screensaver` and accept `--playback-profile projectivy`.
   - **Limits of Separate Audio & Hardware Decode Coverage:** When `DIRECT_VIDEO_ONLY_WITH_SEPARATE_AUDIO` is selected, `:yt-health-harness` validates audio stream selection (`selectBestAudioStream`, AAC preference) and records `separateAudioSelected=true`, but issues its single bounded HTTP byte-range probe (`<= 65,536` bytes) **only against the selected video/manifest URL** (`decision.videoUrl`) to keep network requests strictly bounded (1 media range fetch per video). It does not HTTP-probe separate `audioUrl` tracks or run Android `MediaCodecList` / `DisplayManager` / `ExoPlayer` rendering.
   - **Strict Payload Validation:** `YouTubeStreamSelectionCore.isPlausibleMediaSample` requires valid ISOBMFF/EBML container headers or structured `<MPD>`/`#EXTM3U` tags and rejects arbitrary or truncated bytes even when `Content-Type` claims `video/*` or `audio/*`.
   - Zero extra APK bloat (`:yt-health-harness` is never packaged into `:app`).
3. **Residential YouTube Monitor & Rolling Catalog Queue (`scripts/monitor/`, PR #7):**
   - Lightweight Python + JVM CLI (`:yt-health-harness`) runnable from a home Linux machine or spare Android/Termux device (no Android emulator required).
4. **Safe Removal Proposals, Low-Noise Alerts & Heartbeat (`scripts/monitor/`, this PR):**
   - Conservative removal proposal staging (`removal_proposals.py`), alert deduplication/cooldown (`alerts.py`), dead-man's-switch heartbeat checks (`heartbeat.py`), and manual opt-in notification providers.

---

## 2. Automated Test Coverage

| Layer | Suite | Execution trigger | Requires internet / hardware? |
|---|---|---|---|
| Python monitor, catalog, & release guards | `python3 -m unittest discover -s scripts/tests -v` | Automatic on PR & push (`ci.yml`) | No |
| Dynamic catalog integrity & git progression | `python3 scripts/validate_catalog.py --check-git-progression` | Automatic on PR & push (`ci.yml`) | No |
| Formatting | `./gradlew :app:spotlessCheck :youtube-core:spotlessCheck :yt-health-harness:spotlessCheck` | Automatic on PR & push (`ci.yml`) | No |
| Shared extractor core & CLI harness JVM tests | `./gradlew :youtube-core:test :yt-health-harness:test` | Automatic on PR & push (`ci.yml`) | No |
| Android app JVM unit tests (`betaDebug` + `githubRelease`) | `./gradlew :app:testBetaDebugUnitTest :app:testGithubReleaseUnitTest` | Automatic on PR & push (`ci.yml`) | No |
| Deterministic Android TV emulator suite | `:app:connectedGithubDebugAndroidTest` + `scripts/verify_connected_test_results.py` (excluding `YouTubeStreamingSmokeTest`, `PlaybackSoakTest`, `WallpaperProviderServiceRebootPersistenceTest`) | Matching PR paths or manual dispatch (`tv-smoke.yml`, API 34 emulator separate from JVM CI) | KVM x86 emulator (offline fixtures only) |
| Shared extractor offline boundary check | `java -cp yt-health-harness/build/install/yt-health-harness/lib/* scripts/tests/ExtractorRuntimeCheck.java` | Automatic on PR & push (`ci.yml`) | No (aborts at in-memory `Downloader` boundary) |
| Playback soak stability (60+ transitions) | `PlaybackSoakTest` (`-Pandroid.testInstrumentationRunnerArguments.soakTest=true`) | Manual dispatch / weekly Sunday (`tv-soak.yml`) | KVM x86 emulator |

On TV test failures, `.github/workflows/tv-smoke.yml` and `.github/workflows/tv-soak.yml` upload screenshots, redacted `logcat.txt` (`sig`/`lsig`/`token`/`Cookie`/`Authorization` stripped), `dumpsys meminfo`/`media.codec` diagnostics, and Android test reports.

---

## 3. Why Monitoring Runs on a Residential Connection

GitHub Actions datacenter IPs frequently trigger YouTube anti-bot gates (`SignInConfirmNotBotException` / HTTP `403` / HTTP `429`). Therefore:
- Curation uses yt-dlp to discover and audit candidates. The residential monitor checks approved videos with the app’s NewPipe extractor. A successful curation run cannot establish NewPipe playback health.
- GitHub Actions uses deterministic fixtures for YouTube tests. The packaged JVM check runs NewPipe until it calls an in-memory downloader that raises a controlled exception. No YouTube request leaves the runner.
- Simulation writes under `<state-dir>/simulation/` and cannot issue production heartbeats or alerts. Keep that directory separate from live state.
- Real YouTube checks run on your **home residential IP** via the lightweight JVM `:yt-health-harness` CLI orchestrated by `scripts/monitor/`.
- **Security boundary:** Residential monitor hosts must **never** check out or run untrusted PR code (`pull_request`). Check out only your verified `main` branch or signed commits.

---

## 4. Setting Up Residential Monitoring (Manual Owner Step)

> Nothing is installed or activated on any personal device by PR code. Perform these steps only when ready.

### Option A: Linux Home Computer (systemd timer or cron)

1. Ensure **JDK 21+** and **Python 3.10+** are installed (`yt-dlp` optional for secondary comparison diagnostics).
2. Clone or update a **trusted `main` checkout** at e.g. `/opt/aerialviews-monitor` (never auto-checkout PR branches):
   ```sh
   git clone --branch main --single-branch https://github.com/naveeneppalapally/AerialViews-Plus.git /opt/aerialviews-monitor
   cd /opt/aerialviews-monitor
   ./gradlew --no-daemon :yt-health-harness:installDist
   ```
3. Perform an **offline simulation check** first (zero YouTube network traffic — verifies catalog parsing, Kotlin CLI handoff, stream selection, and alert formatting), then test a manual live run when ready:
   ```sh
   # Completely offline verification (does NOT contact youtube.com):
   python3 -m scripts.monitor.youtube_health_monitor \
     --mode all \
     --daily-sample-size 4 \
     --rolling-batch-size 12 \
     --offline-simulate \
     --state-dir "/tmp/aerialviews-monitor-sim"

   # Live residential check (contacts YouTube via pinned NewPipeExtractor + 64 KB range probe):
   python3 -m scripts.monitor.youtube_health_monitor \
     --mode all \
     --daily-sample-size 4 \
     --rolling-batch-size 25 \
     --state-dir "$HOME/.local/share/aerialviews-plus-monitor"
   python3 -m scripts.monitor.removal_proposals --state-dir "$HOME/.local/share/aerialviews-plus-monitor"
   # Alert preview writes only to local alert_outbox and never consumes live cooldown:
   python3 -m scripts.monitor.alerts --state-dir "$HOME/.local/share/aerialviews-plus-monitor" --dry-run
   python3 -m scripts.monitor.heartbeat --state-dir "$HOME/.local/share/aerialviews-plus-monitor"
   ```
4. **Optional cron entry** (daily at 04:15 local time, quiet unless incident/recovery; **do not** use `&&` after `youtube_health_monitor`, because exit `1` indicates a completed run that detected a genuine YouTube outage and must still record execution heartbeat; skip the heartbeat for exit `>= 2`, including cooldown, exhausted budget, empty batches and invalid runs):
   ```cron
   15 4 * * * cd /opt/aerialviews-monitor && { python3 -m scripts.monitor.youtube_health_monitor --mode all --state-dir "$HOME/.local/share/aerialviews-plus-monitor" >> "$HOME/.local/share/aerialviews-plus-monitor/cron.log" 2>&1; rc=$?; [ "$rc" -le 1 ] && python3 -m scripts.monitor.heartbeat --state-dir "$HOME/.local/share/aerialviews-plus-monitor" >> "$HOME/.local/share/aerialviews-plus-monitor/cron.log" 2>&1; }
   ```
   Or a **systemd user service/timer** (`~/.config/systemd/user/aerialviews-monitor.service` + `.timer` with `OnCalendar=daily`, `RandomizedDelaySec=20m`, and `SuccessExitStatus=0 1` so `ExecStartPost` runs `heartbeat.py` on both healthy `0` and YouTube-outage `1` runs while skipping heartbeat if the harness crashes with `2`).

Local heartbeat freshness is bound to the completed report's timestamp, not the recorder's invocation time. A duplicate, same-time contradiction, older observation or malformed prior heartbeat is withheld without an external attempt. Keep the state directory durable, backed up, and single-writer. Do not delete a damaged watermark to retry. A local-only recording, interrupted send or ambiguous provider response consumes that observation: verify the independent receiver out of band; only a **new** eligible observation can attempt another ping. Local storage or HTTP transport success does not establish independent delivery. Provider pings require explicit enrollment and `--live-ping`; do not conflate a completed run during a YouTube outage with YouTube availability.

### Option B: Spare Android TV / Box via Termux (Lightweight CLI, No Emulator)

Because `:yt-health-harness` is a pure Kotlin/JVM program, it runs cleanly inside Termux without an Android UI or emulator:
1. Install Termux (F-Droid build) on the spare Android device.
2. Inside Termux:
   ```sh
   pkg update && pkg install openjdk-21 python git cronie
   git clone --branch main --single-branch https://github.com/naveeneppalapally/AerialViews-Plus.git ~/aerialviews-monitor
   cd ~/aerialviews-monitor
   ./gradlew --no-daemon :yt-health-harness:installDist
   ```
3. Run the same `python3 -m scripts.monitor.youtube_health_monitor` commands via Termux `crond`.

---

## 5. Configuration Options, Budgets & Coverage Timing

| Parameter | Default | Meaning |
|---|---|---|
| `--mode` | `all` | `daily` (representative check), `rolling` (queue batch), or `all` |
| `--daily-sample-size` | `4` | Representative videos across 1080p, 4K, HDR, and diverse creators/themes |
| `--rolling-batch-size` | `25` | Unique catalog videos per rolling pass |
| `--delay-ms` | `1500` | Inter-request delay (1.5s) to avoid burst rate-limiting |
| `retryAttempts` | `2` | Bounded extractor retries on transient IO/timeout failures only |
| `--widespread-min-failures` | `3` | Distinct failures within one run to group as widespread incident |
| `--cooldown-minutes` | `180` | Retest cooldown window during active widespread outage |

- The monitor reserves up to 35 logical video checks per UTC day across runs sharing the state directory. Retries and HTTP calls within a check are separate. A crash consumes the reservation. An open incident defers checks until its retest time and requires at least three healthy samples by default to recover.
- **Typical single run** `4` daily representative + up to `25` rolling unique videos/day = `~29` metadata/stream extractions + `64 KB` byte-range probes (`< 2 MB` media transfer per day). Never downloads full videos.
- **Dynamic coverage calculation:** `estimated_full_cycle_days = ceil(total_unique_videos / rolling_batch_size)`. At ~771 unique videos and 25/day, a full cycle completes in ~31 days; at 50/day (`--rolling-batch-size 50`), ~16 days. Catalog additions and removals are reconciled automatically on every run without hardcoding catalog totals.

---

## 6. Failure Classification & Safe Removal Policy

`YouTubeFailureClassifier` maps failures into 19 distinct categories:

- **Removal-eligible (only after conservative multi-check proof):** `VIDEO_DELETED`, `VIDEO_PRIVATE`.
- **Non-removal / protected categories:** `REGIONAL_RESTRICTION`, `AGE_RESTRICTION`, `TEMPORARY_UNAVAILABLE`, `NETWORK_OUTAGE`, `DNS_FAILURE`, `TIMEOUT`, `RATE_LIMITED`, `HTTP_403`, `HTTP_429`, `BOT_CHALLENGE`, `EXPIRED_STREAM_URL`, `NEWPIPE_PARSING_FAILURE`, `YOUTUBE_API_CHANGE`, `UNSUPPORTED_CODEC`, `MISSING_SUITABLE_FORMAT`, `MEDIA_DOWNLOAD_FAILURE`, `MONITOR_INFRASTRUCTURE_FAILURE`.

**Safe removal gates (`scripts/monitor/removal_proposals.py`):**
1. Active widespread incident automatically **freezes** all removal proposals.
2. Requires current catalog generation match (stale queue generations are rejected with `STALE_QUEUE_GENERATION`), `>= 3` genuinely independent confirming `VIDEO_DELETED` or `VIDEO_PRIVATE` checks separated by `>= 12` hours each and spanning `>= 48` hours total, and invalidates streaks on any contradictory recovery or ambiguous restriction.
3. Caps removals per proposal (`--max-removals 10`), derives affected segment IDs directly from the validated catalog, and rejects unsafe output directories overlapping repository assets.
4. Stages the proposed catalog into a disposable output directory using `scripts/publish_catalog.py` + `scripts/validate_catalog.py`, preserving all unrelated segment evidence, revocations, and monotonically increasing timestamps. Earlier `staged_catalog/` directories and `PROPOSAL_READY` reports are cleared atomically whenever a subsequent evaluation becomes `FROZEN`, `STALE_QUEUE_GENERATION`, `NO_CANDIDATES`, or `FAILED`, while preserving unrelated files in the proposal directory.
5. **External PR creation and direct pushes to `main` are disabled by default** (`create_pr=False`). Review `removal_proposal.md` locally before deciding whether to apply any catalog update.

---

## 7. Alerts, Incident Recovery & Heartbeat Design

- **Deduplication, pending recoveries & CLI status:** `alerts.py` groups failures under stable incident IDs (`incident:<incident_id>`), tracks delivery and 12-hour cooldowns **independently per external notifier** only after confirmed non-dry-run delivery (`--dry-run` never consumes live cooldown), suppresses daily "all OK" messages by default (`notify_on_success=False`), persists `pending_recoveries` in `alert_state.json` across report replacements and restarts so partial recovery failures retry **only** the failed providers without duplicating succeeded providers, and exits nonzero (`1`) when `--live-send` delivery fails.
- **Replaceable notifiers (`--dry-run` by default):**
  - `LocalReportNotifier` (default local-only JSON preview/audit outbox, capped to 60 files; never counts as external delivery)
  - `GitHubIssueNotifier` (paginated `/issues` search excluding PRs, matching hidden marker tag to deduplicate & close on recovery when `--live-send` + `GITHUB_TOKEN` are explicitly provided)
  - `WebhookNotifier` (Slack/Discord/ntfy/Gotify JSON POST)
  - `EmailNotifier` (SMTP STARTTLS)
- **Independent silent-stop heartbeat detection (free):**
  - **Execution vs. YouTube health:** `heartbeat.py` rejects empty, stale (`> 6h`), or harness-failed (`harness_integrity_ok=false`) reports, while recording a valid execution heartbeat whenever monitoring itself succeeded even if YouTube is experiencing an outage.
  - **Free recommended option:** Create a free [Healthchecks.io](https://healthchecks.io) check (24h period + 6h grace) and pass `--live-ping --ping-url <your-ping-url>` on your home machine after `youtube_health_monitor.py`. If the home machine loses power, internet, or cron stops firing, Healthchecks alerts you independently of GitHub.
  - **Optional GitHub manual & scheduled check:** `.github/workflows/monitor-heartbeat.yml` enforces `max_age_hours` freshness and strict JSON validation against `vars.MONITOR_HEARTBEAT_STATUS_URL`, remaining safely dormant with zero noise when `MONITOR_HEARTBEAT_STATUS_URL` is unset.
- **Bounded retention:** `health_history.jsonl` retains only the newest 90 entries, and `failure_history` keeps at most 12 events per video.

---

## 8. Security, Privacy & Operating Cost

- **Sanitization:** Both `YouTubeFailureClassifier` (`youtube-core`) and `youtube_health_monitor.py` redact `googlevideo.com` hosts and query/header parameters (`sig`, `lsig`, `signature`, `n`, `sparams`, `token`, `key`, `Authorization`, `Cookie`, `X-Goog-*`) before writing logs, JSON reports, or alerts.
- **Zero release/signing touchpoints:** Monitor scripts never touch `version.properties`, keystores, `build.yml`, or `promote-release.yml`.
- **Operating cost:** **\$0/month** (GitHub Actions free tier + Healthchecks.io free tier + existing home computer or spare Android device).

---

## 9. Troubleshooting, Disabling & Rollback

- **Disable monitoring temporarily:** Pause or remove the home cron/systemd timer (`systemctl --user disable --now aerialviews-monitor.timer`) or delete `~/.local/share/aerialviews-plus-monitor/active_incident.json` after resolving a local block. Local playback in the Android TV app continues unaffected (and uses its own in-app circuit breaker).
- **If YouTube extractor tests fail globally (`EXTRACTOR_OR_YOUTUBE_API_BREAKAGE`):** Check whether `yt-dlp` succeeds in the secondary diagnostic; if `yt-dlp` works while `NewPipeExtractor` fails across unrelated videos, a pinned `NewPipeExtractor` update is needed in `gradle/libs.versions.toml` (planned for Phase 3 maintenance).
- **Rollback Phase 2 PRs:** Each Phase 2 PR is scoped cleanly and contains zero catalog mutations or release workflow changes, so any individual PR can be reverted cleanly with `git revert` on `main`.
