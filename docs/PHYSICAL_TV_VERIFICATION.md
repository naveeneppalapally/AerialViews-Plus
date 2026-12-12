# AerialViews+ Physical Android TV Verification Checklist

This checklist complements automated CI and emulator tests. Automated CI uses synthetic local MP4/WebM fixtures and an in-process HTTP Range server (`LocalRangeMediaServer`) on an x86 Android TV emulator, so hardware-specific decode pipelines, HDR panels, real launcher IPC, and residential YouTube edge behavior require final manual verification on a physical TV.

## Proven Automatically vs. Hardware-Only Matrix

| Area | Proven by Automated Tests (CI / Emulator) | Requires Physical Android TV |
|---|---|---|
| In-place upgrade & settings/catalog persistence | Room schema migration tests (`CuratedHistoryPersistenceTest`), `CatalogCategorySettingsTest`, `Projectivy` restart tests | Real `INSTALL_REPLACE_EXISTING` upgrade over currently installed signed release APK |
| Actual YouTube extraction & residential edge | Mocked/deterministic `StreamExtractor` in emulator CI; optional residential `youtube_health_monitor.py` | End-to-end live YouTube playback on residential TV network & real TV NewPipe extraction |
| First rendered frame, position advance, skip latency | `ScreensaverYouTubeBehaviorTest`, `DeviceQualityTest` (`onRenderedFirstFrame` + `currentPosition` delta) | Visual inspection on real TV HDMI panel (smoothness, audio/video sync, zero black flash) |
| Segment bounds, seeking, non-overlap | `ApprovedBoundsPlaybackTest`, `SegmentPlaybackAccuracyTest`, `PlaybackExecutionTest` | Visual verification of clean scenic starts/ends without creator intro/outro leakage |
| Quality & codec selection (`720p`..`4K`, HDR/SDR) | `QualityAndCodecSelectionTest` (JVM selection), `CodecPlaybackIntegrationTest` (720p H.264/VP9, 1080p H.264+AAC) | Real 4K VP9/AV1 hardware decode, tunneled playback, HDR10/HLG tone-mapping on TV panel |
| Network failures & recovery | `NetworkFailurePlaybackTest` (403/404/429/503, corrupt, truncated, slow, broken seek, refused) | Real Wi-Fi/Ethernet disconnect/reconnect transitions on TV OS |
| Projectivy mixing & lifecycle | `WallpaperProviderServiceTest`, `WallpaperProviderServiceMixTest`, `ProjectivyWallpaperPlannerTest` | Live Projectivy Launcher wallpaper rotation, idle/wake transitions, `ProjectivyYouTubeRotationWorker` |
| Memory & decoder stability | `LifecycleAndMemoryStabilityTest` (5 launches, 20 skips), `PlaybackSoakTest` (60 skips) | Extended 15-30 minute hardware soak (`dumpsys meminfo`, thermal/decoder stability) |

---

## Manual Physical TV Verification Checklist

Perform these checks on your personal Android TV / Google TV device only when you choose to test a build:

### 1. In-Place Upgrade & Persistence
- [ ] Confirm current installed version, enabled sources, YouTube quality (`720p`/`1080p`/`1440p`/`4K`/`best`), HDR mode, mix ratio, and selected themes before upgrading.
- [ ] Install the candidate build in-place over the existing installation (without uninstalling first).
- [ ] Verify all settings, theme filters, watched segment history, and Projectivy provider selections are preserved unchanged.
- [ ] Open **Sources -> YouTube -> Refresh Now** and confirm catalog statistics match the expected catalog generation.

### 2. Screensaver Playback & Segment Accuracy
- [ ] Launch the screensaver manually from the app (**Test Screensaver** / `TestActivity`) and via Android system screensaver (`DreamActivity`).
- [ ] Confirm the first video frame renders promptly without prolonged black screen or stuck spinner.
- [ ] Verify playback position advances smoothly and metadata/POI overlays appear at expected times.
- [ ] Press **D-Pad Right** multiple times to skip across videos; confirm each transition loads cleanly without hanging, repeating, or leaking previous audio.
- [ ] Press **D-Pad Left/Right** or seek forward during a curated segment and verify playback remains within the segment's scenic window (no channel intro/outro leakage).

### 3. Resolution, Codecs & HDR/SDR
- [ ] Test **1080p** playback and confirm crisp rendering without frame drops or stuttering.
- [ ] Test **4K (2160p)** playback (on a 4K TV/box) and confirm hardware VP9/AV1 decoding runs smoothly without decoder-busy errors.
- [ ] Test **HDR** mode (`auto`, `on`, `off`) if your TV supports HDR10/HLG; confirm colors are properly tone-mapped (no milky/washed-out image in `auto` on SDR panels).

### 4. Network Interruptions & Failure Recovery
- [ ] Disconnect Wi-Fi/Ethernet mid-playback and verify the screensaver skips or falls back to other enabled sources (e.g., Apple/Local) without crashing or permanently disabling YouTube.
- [ ] Reconnect the network and confirm YouTube playback automatically resumes after cooldown/next cycle without needing app restart.
- [ ] Set **YouTube-only** mode, disconnect the network, launch the screensaver, and verify a clean TV-friendly status message appears (no endless spinner, no rapid retry storm, no burn-in-prone high-contrast static flash). Reconnect and verify recovery.

### 5. Reboot & Lifecycle Persistence
- [ ] Watch several segments, then reboot the Android TV device.
- [ ] Launch the screensaver and Projectivy Launcher after reboot; verify previously watched segments are not immediately repeated and settings remain intact.

### 6. Projectivy Launcher Integration
- [ ] Enable Projectivy wallpaper plugin with mixed sources (test **1:1**, **4:1**, and **8:1** ratios).
- [ ] Observe multiple wallpaper transitions (idle / time elapsed / `ProjectivyYouTubeRotationWorker` 5-8 min rotation) and confirm pacing follows the configured mix ratio.
- [ ] Put the TV to sleep and wake it up; confirm Projectivy wallpaper resumes playing cleanly without black wallpaper or stuck frame.
- [ ] Change a Projectivy setting (e.g., mix ratio or quality) while the launcher is running and confirm the next wallpaper rotation reflects the new setting.

### 7. Hardware Decoder & 15-30 Minute Soak Check
- [ ] Leave the screensaver running continuously for **15-30 minutes** across multiple automatic segment transitions.
- [ ] Confirm no OOM crash, no audio/video desync, no black-screen lockup, and no `decoder busy` exhaustion.
- [ ] Optionally inspect `adb shell dumpsys meminfo com.naveen.aerialviewsplus` before and after the 30-minute run to confirm memory stabilizes.
