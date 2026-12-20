# Dependency maintenance

Renovate proposes pull requests; the owner reviews and merges them. Nothing here signs or publishes an APK, adds a runner schedule, or changes app dependencies. Use the existing [Dependency Dashboard](https://github.com/naveeneppalapally/AerialViews-Plus/issues/12), not a second bot or alert.

## What the policy does

- NewPipeExtractor may be proposed on **any day**. Keep the Maven datasource pointed at JitPack: a Git tag alone does not establish artifact availability. Compare only stable, literal `vMAJOR.MINOR.PATCH` versions. Numeric aliases, snapshots, commit hashes and prereleases must not replace the catalog's prefixed coordinate.
- All other Gradle catalog and Gradle Wrapper proposals use the existing weekly window (Monday, 00:00–03:59 UTC). JUnit/Jupiter/Platform and MockK **patches** can share a test-only PR; Media3 modules stay together. Production libraries, Firebase, NewPipeExtractor, Kotlin/KSP, Gradle and AGP still require manual review. Three concurrent PRs maximum; no automerge. A weekly window controls **new proposals**, not every registry read or rebase. Mend decides when the bot actually runs; a repository cannot guarantee a 24-hour polling interval.
- For a NewPipe PR, check the exact tagged POM, the offline extractor runtime check, unit suites and triggered TV smoke. For Gradle, verify the wrapper checksum; for Kotlin/AGP, check compatibility together. Do not approve on a version number or green registry result alone.
- This is a dependency policy for the Android build. Python CI ranges and separately pinned offline bundle fixtures are reviewed together manually; GitHub Actions are audited, not updated by the bot. Do not expand a Renovate installation's permissions or include signing/release workflows just to scan them.

## Verification and hosted status

Validate the proposed repository config, not global settings:

```sh
npx --yes --package=renovate@45.44.5 renovate-config-validator --strict --no-global renovate.json
```

The offline policy regression uses the same pinned release's own preset resolver, package matcher, schedule evaluator and version comparator (not a reimplementation). From the repo root, install Renovate in a disposable directory once; the test itself makes no external requests:

```sh
tool_dir=$(mktemp -d)
npm install --prefix "$tool_dir" --no-save renovate@45.44.5
TZ=UTC RENOVATE_PACKAGE_DIR="$tool_dir/node_modules/renovate" node --test scripts/tests/renovate_policy.mjs
```

For a read-only preview with that version, run `renovate --platform=local --dry-run=lookup` from a disposable copy. This contacts registries but cannot create a branch, PR or issue. A successful exit does not mean every dependency resolved: check the extracted coordinate and its update or lookup warning. [Local platform](https://docs.renovatebot.com/modules/platform/local/) · [Scheduling](https://docs.renovatebot.com/key-concepts/scheduling/)

**Observed 2026-12-20:** Renovate created [onboarding PR #11](https://github.com/naveeneppalapally/AerialViews-Plus/pull/11) and dashboard #12. The dashboard lists NewPipe among updates awaiting schedule and reports Maven Central rate limiting. The catalog pins `v0.27.1`; JitPack lists both `0.27.2` and `v0.27.2`. The [upstream tag](https://github.com/TeamNewPipe/NewPipeExtractor/releases/tag/v0.27.2) and [exact Maven POM](https://jitpack.io/com/github/TeamNewPipe/NewPipeExtractor/v0.27.2/NewPipeExtractor-v0.27.2.pom) exist. The local Renovate Gradle manager selected exactly one candidate, `v0.27.2`, against that registry. No dependency was upgraded. See [JitPack's version list](https://jitpack.io/com/github/TeamNewPipe/NewPipeExtractor/maven-metadata.xml).

The dashboard was created on December 14, before JitPack published the listed prefixed update on December 19. Its content is stronger recent discovery evidence than an issue edit timestamp alone; it is not proof of today's successful complete job or the app's current grants. Verify the repository selection and latest job in the [Mend portal](https://developer.mend.io/github/naveeneppalapally/AerialViews-Plus) when available to the installation owner. The health checker should continue to report limited evidence, not infer a failure from a quiet week or a recovery from a human edit.

## GitHub Actions audit (2026-12-20)

CI, TV and monitoring already pin `actions/checkout` 7.0.1, `setup-python` 7.1.0, `setup-java` 6.3.0, `upload-artifact` 7.0.2, `download-artifact` 8.0.2 and `attest` 4.2.2 where used. These match the corresponding official stable tags checked on this date.

1. In a separate normal CI review, pin the emulator action's floating `v2` in TV smoke/soak to the [verified v2.38.0 commit](https://github.com/ReactiveCircus/android-emulator-runner/commit/a421e43855164a8197daf9d8d40fe71c6996bb0d). Review the diff since the last known working run; a tag is not a playback test.
2. Separately, **only with release-owner approval**, review `build.yml` and `promote-release.yml`: move their checkout v4, setup-python v5 and setup-java v4 references, where used, to the exact newer SHAs already tested in normal CI; pin attest v4. Check runner/runtime prerequisites first. Do not dispatch a release to test an upgrade.

No extra scheduled Actions minutes or paid infrastructure. Actual dependency PRs still consume normal CI/TV minutes. Keep bot configuration and Actions upgrades independently reviewable.
