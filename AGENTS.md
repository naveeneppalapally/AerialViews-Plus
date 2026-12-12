# AerialViews+ — AGENTS.md

Instructions for AI coding agents working on the **AerialViews-Plus** fork (`naveeneppalapally/AerialViews-Plus`, forked from `theothernt/AerialViews`).

## Project at a glance
- Android screensaver and Projectivy Launcher wallpaper app for TV / Google TV / phones (Nvidia Shield, Fire TV, Google TV Streamer, Android TVs/phones).
- Adds a curated YouTube source powered by on-device `NewPipeExtractor` resolution (`libs.versions.toml`), trimmed/audited segment bounds (`app/src/main/assets/youtube_catalog/`), OTA catalog syncing (`RemoteCatalogUpdater`), in-app GitHub release checks (`UpdateCheckerHelper`), and Projectivy mixed-ratio playlist pacing.
- Stack: Kotlin 2.4+, Android Gradle Plugin 9+, JDK 21+, Kotlin Coroutines + Flow, kotlinx.serialization, Room 3 (KSP), Coil 3, ExoPlayer/Media3, NewPipeExtractor, Ktor server (bundled message API, default port 8081), Kotpref, Firebase (Crashlytics/Perf/Analytics).
- Application ID: `com.naveen.aerialviewsplus` (code package namespace remains `com.neilturner.aerialviews`). Always build with the Gradle wrapper `./gradlew`.

## Modules
- `:app` — main application.
- `:projectivyapi` — API used by the Projectivy launcher.
- `:baselineprofile` — baseline (startup) profile.
- `:microbenchmark` — macrobenchmarks (run on a device; not part of CI unit tests).

## Flavors & build types
- Flavor dimension `version`; flavors: `github`, `beta` (default), `googleplay`, `googleplaybeta`, `amazon`, `fdroid`.
- Build types: `debug` (applicationIdSuffix `.debug`, minify off, LeakCanary on) and `release` (R8 code shrinking + resource optimization via `optimization { enable = true }`). Keep rules live in `app/src/main/keepRules/*.keep` — the `keepRules` source set, auto-discovered by AGP 9.3+. There is no `proguard-rules.pro`.
- Use the **beta** flavor for local development and verification. Debug variant = `betaDebug`; release variant = `betaRelease`.

## Build commands (prefix with `:app`)
| Goal | Command |
|---|---|
| Run unit tests | `./gradlew :app:testBetaDebugUnitTest` |
| Lint (spotless) | `./gradlew :app:spotlessCheck` |
| Auto-format | `./gradlew :app:spotlessApply` |
| Debug APK | `./gradlew :app:assembleBetaDebug` |
| Install on device | `./gradlew :app:installBetaDebug` |
| Release APK (signed) | `./gradlew :app:assembleBetaRelease` |

## Verify a code change
```sh
python3 -m unittest discover -s scripts/tests -v
python3 scripts/validate_catalog.py --check-git-progression
./gradlew :app:spotlessApply :app:testBetaDebugUnitTest :app:testGithubReleaseUnitTest :app:spotlessCheck :app:assembleBetaDebug
```
Run Python script tests, dynamic catalog compatibility checks, and JVM unit tests before pushing.

## Releases & version monotonicity
- **Owner instruction:** Treat every existing signing secret, keystore and backup as potentially the only surviving copy. Never delete, move, replace, rotate, overwrite or expose any of them. Do not assume a local backup exists. Only the owner initiates release sessions. Tests and merges never authorize signing or publication.
- Distributed GitHub releases use the `github` flavor (`AerialViews-Plus-v<version>.apk`) built cleanly in two separate `workflow_dispatch` workflows sharing a single `release-ops` concurrency group and restricted to `refs/heads/main`:
  - `.github/workflows/build.yml` (`environment: release-signing`) records a versionCode reservation before replacing a rejected draft or signing a private **Draft** GitHub Release. Signed APKs must never be uploaded as public workflow artifacts. The workflow reports the release ID, asset ID, commit SHA, `versionCode`, and SHA-256.
  - `.github/workflows/promote-release.yml` (`environment: release-production`, `permissions: contents: write, actions: read`) validates those bound identifiers, re-verifies assets and tag refs immediately before promotion without rebuilding or holding keystore secrets, and promotes the exact Draft release (`draft=false`).
- Prefer read-only repository defaults. The candidate job uses `contents: write` (which permits Release API writes), `actions: read`, and GitHub's `id-token: write` and `attestations: write` for allocation proofs. Protect `main`, restrict both environments to it and require owner approval for production. Never change existing signing secrets as part of configuring these protections.
- The dedicated `release-allocations` branch holds only public allocation metadata and a GitHub attestation. Protect it against deletion and force pushes while allowing fast-forward reservations. Only the owner should select `initialize_ledger` on the first ever candidate using this workflow, after checking prior allocations. Never reinitialize lost history. Restore the original branch instead. An interrupted run consumes its reservation. Offline plans are estimates from `version.properties` alone.
- `version.properties` holds the monotonic release floor (`lastPublishedVersionName`, `lastPublishedVersionCode`, `expectedSignerSha256`), and `scripts/verify_apk_upgrade.py` enforces strictly increasing `versionName` and `versionCode` across `version.properties`, paginated GitHub releases, existing drafts, and candidate allocation ledgers (never derive `versionCode` from `github.run_number`).
- Upstream `.github/workflows/release.yml` has been removed so tags never launch conflicting builds.
- `.github/workflows/apk-downloads.yml` tracks paginated `.apk`-only non-draft/non-prerelease downloads on the `stats` branch (`apk-downloads.json`), while `UpdateCheckerHelper` reads GitHub Releases API JSON directly without fetching `update-metadata.json` when unnecessary.

## Testing
- JVM unit tests live in `app/src/test`. Framework: JUnit 5 (Jupiter) via `de.mannodermaus.android-junit5`, MockK for mocks, `kotlinx-coroutines-test` for coroutines.
- Task naming follows `<Flavor><BuildType>` (`testBetaDebugUnitTest`, `testGithubReleaseUnitTest`).
- CI (`.github/workflows/ci.yml`) runs automatically on `push` to `main`, `pull_request` to `main`, and `workflow_dispatch`: Python tests (`scripts/tests`), dynamic catalog validation (`scripts/validate_catalog.py --check-git-progression`), `:app:spotlessCheck`, `:app:testBetaDebugUnitTest`, `:app:testGithubReleaseUnitTest`, and unsigned/debug `:app:assembleBetaDebug`.
- Instrumentation tests live in `app/src/androidTest` (18 Kotlin test files covering screensaver playback, YouTube segment bounds, Projectivy `WallpaperProviderService`, reboot persistence, migration guards, quality, and catalog fixtures). `.github/workflows/tv-smoke.yml` runs `ScreensaverYouTubeBehaviorTest` on a KVM-accelerated API 34 Android TV emulator on PRs and `workflow_dispatch`.
- Python curation, catalog publishing, and release verification tests live in `scripts/tests` (`unittest`).
- Test logging is verbose (full stack traces, started/skipped/passed/failed, stdout shown) — keep it.

## Code style
- `kotlin.code.style=official`, enforced by Spotless (`com.diffplug.spotless`) with ktlint. Run `:app:spotlessApply` before finishing a change; `:app:spotlessCheck` must pass. Spotless also runs automatically as part of `check`. Its `misc` format trims trailing whitespace and enforces a final newline, but it is declared in `:app`, so it only covers files under `app/` (Kotlin sources in `app/src` and any `app/**/*.md`); root-level docs such as this file are **not** checked (Spotless rejects targets outside the project dir).
- Kotlin idioms: prefer small, pure functions; coroutines + Flow for async; sealed classes for UI state; null-safety (avoid `!!` on injected/optional values).
- ViewBinding is enabled (`buildFeatures.viewBinding = true`).
- `src/common/java` holds code shared by all flavors except F-Droid; F-Droid substitutes its own `src/fdroid/java` (e.g. a no-op `FirebaseHelper`), and flavor-specific resources live in `src/<flavor>/res`.

## Architecture & conventions
- Packages under `com.neilturner.aerialviews`: `data` (storage/network/db), `models`, `providers` (media sources, e.g. immich, nextcloud memories, webdav, samba, custom feeds, local, Amazon/Apple), `services` (media playback + Ktor message API), `ui` (leanback screens + `ui/core` helpers), `utils`, `testconfig` (runtime test-config receiver, `-PtestConfig=true` only).
- Preferences via Kotpref (e.g. `GeneralPrefs`).
- Room 3 DB (KSP codegen; schemas exported to `app/schemas`) — commit the schema JSON. The DB is a cache: it uses `fallbackToDestructiveMigration(dropAllTables = true)` plus `AutoMigration`s, so hand-written migrations are not normally needed.
- `BuildConfig` fields: `OPEN_WEATHER` (per variant from `secrets.properties`), `BUILD_TIME`, and `TEST_CONFIG` (only enabled with `-PtestConfig=true`).
- Keep logic testable: place business logic in pure functions under `utils`/`ui/core` and add unit tests.

## Environment
- Always use `./gradlew` (the wrapper), never a system Gradle. JDK 21+ is required: CI and the library modules' `jvmToolchain(21)` pin 21, and newer JDKs (e.g. 25) also build.
- On Windows, pass `--no-daemon` to Gradle commands (e.g. `./gradlew --no-daemon :app:spotlessCheck`) to avoid stale/locked daemon JVMs.
- Repositories are centralized in `settings.gradle.kts` (`FAIL_ON_PROJECT_REPOS`) and dependency versions in `gradle/libs.versions.toml`. Add new deps/versions in the catalog, not in build files.
- When bumping Gradle, keep `distributionSha256Sum` in `gradle/wrapper/gradle-wrapper.properties` in sync — never hand-edit `distributionUrl`. Run `./gradlew wrapper --gradle-version <ver> --gradle-distribution-sha256-sum <sha>` twice (so the new version regenerates the scripts/JAR), using the `-bin` checksum (this repo does not use `-all`) from https://gradle.org/release-checksums or `https://services.gradle.org/distributions/gradle-<ver>-bin.zip.sha256`. The sum is only verified at download time, so confirm with `grep distributionSha256Sum gradle/wrapper/gradle-wrapper.properties`. AGP is not part of the wrapper: bump it in `gradle/libs.versions.toml` and leave this file alone.

## Git / hygiene
- Do not commit build outputs (`app/build/`, `.gradle/`), `*.apk/aab`, or `*.log`.
- Do not add secrets, keystores.
- Stage only intended files and write concise, repo-style commit messages. Commit only when explicitly asked.
