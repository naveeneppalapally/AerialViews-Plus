# Screensaver crash and stream selection: 2026-10-03

## Confirmed TV failure

The TV crash buffer records an AerialViews+ main-thread IllegalArgumentException at VideoPlayerHelper.setupMediaSource line 234. The low-level playback function imposed a 180-second minimum on every segment, including five legacy catalog windows that the migration explicitly admits with exact original bounds. Source admission and playback had inconsistent policies. The source admission rule remains 180 seconds for new approvals. Playback now accepts admitted positive ordered bounds, checks millisecond-to-microsecond overflow, and clips the merged audio/video timeline. Synchronous player preparation failures now use the existing error/recovery callback instead of escaping the main coroutine.

## Git comparison and quality

The established git screensaver route prefers adaptive manifests, then video-only streams with separate audio. The new catalog route instead called NewPipeHelper with progressive preference and disabled manifest preference by default. That regression is corrected by reusing the existing NewPipeStreamExtractor with the screensaver settings. On-demand extraction still performs no YouTube searches and stores no raw media.

The 1080p-on-720p supersampling logic is still present in git and the current code. The TV reports 1280x720 and has a 1080p quality preference. Those settings are preserved. The corrected resolver restores adaptive/video-only selection while the existing Media3 track selector enforces the chosen quality cap. A first-render diagnostic records actual coded dimensions, MIME type, bitrate and view size without claiming that a selected stream was rendered merely from its metadata. No subjective sharpness gain is asserted without physical playback measurements.

## Washed-out color investigation

The catalog-specific setVideoEffects(emptyList()) call also changed the display pipeline. In the pinned Media3 1.11.0 renderer, a non-null effects list enables a PlaybackVideoGraphWrapper and VideoSink, including when the list is empty. The previous git player only invokes effects when the user explicitly enables Vivid. The unconditional catalog call is removed. Existing Vivid preferences remain effective instead of being silently overridden; no forced saturation or invented HDR mode is added. The TV's Android display report advertises no HDR types. This supports checking native SDR range/transfer handling, but cannot by itself establish the cause of every perceived tint. The new first-frame log records ColorInfo for the actual selected rendition.

Primary implementation evidence: [pinned Media3 renderer](https://github.com/androidx/media/blob/1.11.0/libraries/exoplayer/src/main/java/androidx/media3/exoplayer/video/MediaCodecVideoRenderer.java). Emulator regressions inspect its actual effects state after catalog setVideo, checking both Vivid disabled and explicitly enabled. These are software-path checks, not a measured optical color comparison.

## Next-segment preloading

The legacy preload route substituted a temporary streaming URI for the catalog page URI. That could break authoritative source validation at reservation and used a different stream-selection route. Catalog preloading now uses the same high-quality resolver and a bounded, single-rendition, 60-second in-memory cache. Playback keeps the original catalog identity through reservation. Cache identity includes the page URL and quality; expired preloads resolve again. Preloading neither reserves history nor changes the published interval. Tests exercise reuse, quality invalidation and a sibling segment retaining its own metadata without changing the ledger.

## Verification

Verification results and device deployment status are recorded after the completed build/tests in the companion JSON. New regressions exercise actual decoded video/audio bounds for an admitted 90-second clip, preparing all five bundled short legacy windows, invalid/overflowing playback bounds, and the catalog resolver retaining 1080p high-quality extraction options and authoritative metadata. Synthetic tests run only on the disposable emulator. User TV databases and preferences are not cleared.

The final build passes 408 JVM tests and 19 selected Android TV emulator tests (32.259 seconds). The replacement APK was installed on the MiTV-AXFR0 at 192.168.1.4, using the existing com.naveen.aerialviewsplus.debug package. All 11 settings/database files were byte-identical before and immediately after installation. Only this AerialViews package remains installed. The owned emulator was closed after verification.

Actual TV playback rendered three catalog segments, including remote SKIP_NEXT transitions, at 1920x1080 on the 1280x720 display. The selected frames report BT709, limited range, SDR SMPTE 170M, 8-bit VP9. SurfaceFlinger now reports V0_BT709 for the video layer, an identity color transform and full opacity, whereas the earlier GPU-output surface reported UNKNOWN. The app remained alive across the captured 75 seconds after first render without a new app crash, player error or false exhaustion message. This verifies restored display metadata and transitions; the user's subjective tint confirmation remains pending, and an optical same-frame comparison was not performed.

Final APK: release-review/AerialViewsPlus-screensaver-quality-fix-1.3-debug.apk. SHA-256: cf1887d40d147e6d3905e5e20a96fb69bc5b4bbae3818b6857fe1461b10c6c0b. Detailed results: [verification JSON](screensaver-crash-quality-verification-2026-10-03.json).

Official implementation references: [Media3 clipping](https://developer.android.com/reference/androidx/media3/exoplayer/source/ClippingMediaSource) and [track selection](https://developer.android.com/reference/androidx/media3/common/TrackSelectionParameters.Builder).
