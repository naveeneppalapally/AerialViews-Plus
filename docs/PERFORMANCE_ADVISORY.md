# TV performance and compatibility: advisory evidence

The normal API 34 TV Smoke and weekly endurance workflows remain the functional checks. **TV performance advisory** is an optional manual workflow, with no schedule, alerts, baseline writer, production credentials or release gate. Choose **one** TV API (26, 28 or 34) on a reviewed ref. No paid runner or service. A failed fixture stays failed; don't retry to turn it green.

### What runs

A standard GitHub-hosted Ubuntu runner boots a single x86 Android TV emulator (4 virtual CPU, 4 GiB RAM, software graphics). The existing network fence applies *before* installation or execution; the host may fetch build dependencies but the guest has only local fixture traffic. The runner checks the actual API/ABI and checkout SHA, uses JDK 21 and the wrapper, and selects methods with `python3 scripts/performance_advisory.py methods`. Its JUnit XML must contain exactly the named methods, once each, with no skip, failure or error; aggregate JUnit counts, when provided, must match the actual method rows. Compilation is not execution.

Fixtures cover real H.264 + separate AAC, DASH attribution, HLS completion, finite segments, stall recovery/rendering on a replacement player, a real cross-UID Projectivy grant and seek, Apple certificate policy, settings/catalog persistence, pause/resume, and repeated teardown. Local instrumentation is not a live YouTube or physical TV test. The cold-start probe is for the **settings activity**, not first screensaver frame: one warmup discarded, three force-stopped process launches (`am start -W`). It does not flush disk or OS caches.

Performance JSON records:
- Monotonic player-ready and first-frame callback timings; a deterministic local 404 regression ensures a playback error waking the latches cannot count as a frame.
- Ten skip-to-render observations and five process-warm screensaver starts to **observed** rendered frame (includes polling). Raw samples, median and median absolute deviation; a single sample has no useful variability estimate.
- Post-GC Java/native heap and PSS deltas and process CPU milliseconds over five cycles. Heap allocation and PSS are not interchangeable. This does not measure process CPU utilization %, native PSS, or hardware decoder allocation counts. Teardown has functional release checks, not a numerical lifetime trace.
- Frame drops with rendered-frame denominator (very small counts are not evidence of smoothness). Missing or duplicate logs mean **unavailable**, never zero. Measurements from compiled/skipped/missing tests cannot stand in for execution.

Output is current-job JSON + Markdown and a checksum list, not raw logcat/APKs. Packaging and runtime reporting are independent after successful instrumentation. Available reports (including partial runtime measurements) are retained even when the other stage fails; an incomplete measurement job is not green. Retention: three days. Each report records run/attempt, source SHA, actual API/ABI/image fingerprint, emulator revision, runner image/revision/CPU, fixture protocol and hashes for its evidence. Download before expiry if you want to retain a baseline. Runner identity fields are captured from the current job, not independently attested through the GitHub API. A standalone/manual import is labelled owner-supplied, not a verified hosted observation. Do not compare it with a hosted report. Before pinning a hosted baseline, check the successful GitHub run/attempt, head SHA, job and artifact digest against the downloaded archive; the pinned digest is of the trusted owner-selected report JSON, which by itself is not a GitHub attestation.

A new XML timestamp or commit label does not prove a new measurement. Comparisons reject reused method logs or cold-launch source hashes, incomplete source identities and contradictory hosted attempts. Equal numerical samples from distinct sources are valid. The runner records capture times around each cold launch and checks that hosted XML, logs and cold samples belong to the current collection window. An activity launch cannot exceed its enclosing host measurement span. Missing or ambiguous individual metrics stay unavailable. Durations must be positive; zero dropped frames and signed memory deltas remain valid. Older reports without the necessary evidence remain descriptive, not comparison baselines.

### APK sizes

From the repository root, with Android SDK build-tools on the computer:

```sh
python3 scripts/performance_advisory.py apk PATH/TO/app-github-debug.apk \
  --commit FULL_SHA --out new-debug.json > new-debug.md
```

For debug packaging, successful signature verification, the manifest and AGP variant identify the debug lane; no official signer identity is inferred from SDK-specific certificate display text. For locally built APKs keep the actual adjacent AGP `output-metadata.json`. The manifest, variant, app ID, version and unsplit output must match; fixture-enabled debug is a separate context. For an existing publicly distributed asset add `--published`: the manifest must be non-debuggable and the signer must match the existing public certificate pin. Never build a signed release for this measurement. Establish **separate** baselines for regular debug, test-fixture debug, unsigned/minified GitHub release and published release. Non-minified-release variants are intentionally not treated as minified. Unsigned size is not published signed size.

Once the owner selects an immutable earlier report, add `--baseline old.json --baseline-sha256 VERIFIED_DIGEST`. The output path must be new; nothing promotes a baseline. Compare like variant, test fixture, signing, SDK and runtime contexts. Identical replayed evidence is not an independent new run. Entries show compressed deltas. ZIP overhead includes signing blocks, ZIP directory/headers and padding. Individual library contributions are **not identifiable** from optimized, merged DEX/resources alone; investigate changes with the matching Gradle runtime dependency graph/R8 mapping rather than attributing bytes by guesswork.

**Measured public asset:** [v1.5.2](https://github.com/naveeneppalapally/AerialViews-Plus/releases/tag/v1.5.2), tag commit `5b747a11284d72b574dda7ce02cf2961cd98af53`, APK SHA-256 `b2727e1b5d23b409eebddf138aa806ef266c3d54dcf482a56829ab64308656a5`. Official certificate verified. Total **8,055,053** bytes; compressed ZIP members 7,939,777; uncompressed members 15,245,359; overhead 115,276. Compressed groups: DEX 4,319,193 (2 files), resources 3,281,495, catalog 142,080, other assets 47,136, native libraries 22,900, other 126,973. No current comparable published release or measured production growth is implied.

**Existing real runtime example:** [TV Smoke 51319081198, attempt 1](https://github.com/naveeneppalapally/AerialViews-Plus/actions/runs/51319081198/attempts/1), head `2d83dfa3652c064b22ee7cb9c9e0c6b741ed0c36`, verified artifact SHA-256 `3215ee76c073719705914340037a9e683072310f0b6f8079e87f72a9bd0a26f6`. Per-method logs: player ready 150 ms, first frame 142 ms, ten skips median 1,625.5 ms (1,544–1,739), five-cycle Java/native deltas +375/+848 KiB, 0 dropped with only 1 rendered frame counted in that particular sample. **No new-source performance comparison**: that run lacks the new protocol/context.

### Coverage and interpretation

Project config: min 24, target 35, compile 37. Official [Android TV SDK image index](https://dl.google.com/android/repository/sys-img/android-tv/sys-img2-1.xml) checked 2026-12-27: x86 images listed for 24–30, 34 and 36; 36 also lists x86_64. No API 35 Android TV entry was found; [generic Google APIs images](https://dl.google.com/android/repository/sys-img/google_apis/sys-img2-1.xml) include API 35 x86_64. Availability does not mean a test ran. Recheck before extending coverage.

| Target | Evidence boundary |
| --- | --- |
| 34 TV | Existing full Smoke + endurance primary. Optional matched measurements; emulator/software codec only. |
| 26/28 TV | Optional focused suite exercises first seekable provider API and Android 9 trust/network behavior. No compatibility claim until successful run and actual method XML. 27, 29 and 30 are not substitutes for those exact systems. |
| 24/25 TV | Supported minSdk, no seekable API 26 relay; direct-media fallback/launcher and storage behavior remain unverified on these versions. |
| 35+ | Generic emulator can test platform APIs/storage/lifecycle; not Leanback launcher behavior, OEM-specific networking, display modes or real HDR. TV 36 is available, not part of the recurring matrix. |

Restricted network queries/USB media access still depend on OEM and provider; synthetic settings persistence is not an actual in-place upgrade. For upgrade validation use only a disposable emulator and two matching **test** application IDs/signers, seed version N prefs/catalog, replace with N+1, assert preserved selections and rollback behavior. No real keystore, release build, physical device, or production catalog is needed. Not implemented as a recurring job.

**Decision rule:** numerical changes are descriptive. Maintain several independent matched runs on known-good and candidate revisions and review sample spread; don't label a single result or runner/image change a regression. No automatic promotion, fixed noisy thresholds, new daily incident or heartbeat. Manual tests disabled/not dispatched are not outages. One optional job, 45-min timeout, 0 recurring minutes when idle. Existing three TV Smoke jobs were ~12–15 min each; actual focused duration and compressed artifact bytes are unknown until execution. Existing evidence: [GitHub Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions) (standard public hosted runner; do not use larger or private billed runners).
