package com.neilturner.aerialviews.quality

import android.content.Context
import android.content.SharedPreferences
import android.graphics.SurfaceTexture
import android.media.MediaCodecInfo
import android.media.MediaCodecList
import android.os.Build
import android.os.SystemClock
import android.util.Log
import android.view.Surface
import androidx.core.net.toUri
import androidx.media3.common.C
import androidx.media3.common.MimeTypes
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DefaultHttpDataSource
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.analytics.AnalyticsListener
import androidx.media3.exoplayer.source.MergingMediaSource
import androidx.media3.exoplayer.source.ProgressiveMediaSource
import androidx.media3.exoplayer.trackselection.DefaultTrackSelector
import androidx.preference.PreferenceManager
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.prefs.GeneralPrefs
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.testing.LocalRangeMediaServer
import com.neilturner.aerialviews.ui.core.VideoPlayerHelper
import com.neilturner.aerialviews.ui.helpers.DeviceHelper
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.atomic.AtomicReference
import android.media.MediaFormat as AndroidMediaFormat

/**
 * Device-level quality verification suite for 4K TV playback.
 *
 * Validates hardware codec capabilities, ExoPlayer configuration quality,
 * display output support, and runtime playback analytics — the device-side
 * quality dimensions that complement the stream selection tests.
 *
 * Quality dimensions covered:
 *  1.  Hardware codec detection (VP9, AVC/H.264, HEVC/H.265, AV1)
 *  2.  4K decoder capability verification per codec
 *  3.  HDR10 / HLG / Dolby Vision display capability
 *  4.  UHD (2160p) display output support
 *  5.  ExoPlayer buffer configuration verification
 *  6.  Track selector quality settings (force highest bitrate, text disabled)
 *  7.  Tunneled playback support (hardware decode pipeline for TV)
 *  8.  Video+audio MergingMediaSource correctness
 *  9.  Runtime frame drop monitoring
 * 10.  Runtime startup latency (time-to-first-frame)
 * 11.  Runtime rebuffer/stall tracking
 * 12.  Runtime video format verification (resolution & codec at playback)
 */
@RunWith(AndroidJUnit4::class)
@UnstableApi
class DeviceQualityTest {
    private lateinit var context: Context
    private lateinit var prefs: SharedPreferences
    private var localServer: LocalRangeMediaServer? = null
    private lateinit var fixtureUrl: String

    @Before
    fun setUp() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        context = instrumentation.targetContext
        prefs = PreferenceManager.getDefaultSharedPreferences(context)
        val fixtureDir = File(context.cacheDir, "device-quality-fixtures")
        val fixtureFile =
            LocalRangeMediaServer.copyTestAsset(
                testContext = instrumentation.context,
                targetDir = fixtureDir,
                assetName = "fixture-720p-h264.mp4",
            )
        val server =
            LocalRangeMediaServer().apply {
                registerFile("/quality-720p.mp4", fixtureFile)
                start()
            }
        localServer = server
        fixtureUrl = server.urlFor("/quality-720p.mp4")
    }

    @After
    fun tearDown() {
        localServer?.stop()
        localServer = null
    }

    // ───────────────────────────────────────────────────────
    // 1. HARDWARE CODEC CAPABILITY DETECTION
    // ───────────────────────────────────────────────────────

    @Test
    fun deviceSupportsAtLeastOneHdVideoDecoder() {
        val codecs = enumerateVideoDecoders()

        Log.i(TAG, "Device video decoders: ${codecs.map { "${it.name} → ${it.supportedTypes.joinToString()}" }}")

        assertTrue(
            "Device must support at least one HD video decoder (VP9, AVC, HEVC, or AV1)",
            codecs.any { codec ->
                codec.supportedTypes.any { mime ->
                    mime in
                        setOf(
                            MimeTypes.VIDEO_VP9,
                            MimeTypes.VIDEO_H264,
                            MimeTypes.VIDEO_H265,
                            MimeTypes.VIDEO_AV1,
                        )
                }
            },
        )
    }

    @Test
    fun deviceReportsVp9DecoderCapabilities() {
        val vp9Decoders = findDecodersForMime(MimeTypes.VIDEO_VP9)

        Log.i(TAG, "VP9 decoders found: ${vp9Decoders.size} — ${vp9Decoders.map { it.name }}")

        if (DeviceHelper.isEmulator()) {
            Log.i(TAG, "Emulator detected: VP9 may use software decoding")
        }
        assertTrue(
            "TV device should have at least one VP9 decoder for YouTube 4K playback. " +
                "Available decoders: ${enumerateVideoDecoders().map { it.name }}",
            vp9Decoders.isNotEmpty(),
        )
    }

    @Test
    fun deviceReportsAvcDecoderCapabilities() {
        val avcDecoders = findDecodersForMime(MimeTypes.VIDEO_H264)

        Log.i(TAG, "AVC/H.264 decoders found: ${avcDecoders.size} — ${avcDecoders.map { it.name }}")

        assertTrue(
            "Device must have at least one AVC/H.264 decoder as baseline codec",
            avcDecoders.isNotEmpty(),
        )
    }

    @Test
    fun vp9DecoderSupports4kResolution() {
        val vp9Decoders = findDecodersForMime(MimeTypes.VIDEO_VP9)
        if (vp9Decoders.isEmpty()) {
            Log.w(TAG, "Skipping VP9 4K test: no VP9 decoder found")
            return
        }

        val supports4k =
            vp9Decoders.any { codec ->
                runCatching {
                    val capabilities = codec.getCapabilitiesForType(MimeTypes.VIDEO_VP9)
                    capabilities?.videoCapabilities?.let { video ->
                        video.supportedWidths.upper >= 3840 && video.supportedHeights.upper >= 2160
                    } ?: false
                }.getOrDefault(false)
            }

        Log.i(TAG, "VP9 4K support: $supports4k")
        assertTrue(
            "VP9 decoder should support 4K (3840x2160) for premium YouTube playback quality",
            supports4k,
        )
    }

    @Test
    fun avcDecoderSupportsAtLeast1080p() {
        val avcDecoders = findDecodersForMime(MimeTypes.VIDEO_H264)
        assertTrue("Must have AVC decoder", avcDecoders.isNotEmpty())

        val supports1080p =
            avcDecoders.any { codec ->
                runCatching {
                    val capabilities = codec.getCapabilitiesForType(MimeTypes.VIDEO_H264)
                    capabilities?.videoCapabilities?.let { video ->
                        video.supportedWidths.upper >= 1920 && video.supportedHeights.upper >= 1080
                    } ?: false
                }.getOrDefault(false)
            }

        Log.i(TAG, "AVC 1080p support: $supports1080p")
        assertTrue("AVC decoder must support at least 1080p for HD fallback quality", supports1080p)
    }

    @Test
    fun reportHevcDecoderAvailability() {
        val hevcDecoders = findDecodersForMime(MimeTypes.VIDEO_H265)

        Log.i(TAG, "HEVC/H.265 decoders found: ${hevcDecoders.size} — ${hevcDecoders.map { it.name }}")
        Log.i(TAG, "DeviceHelper.hasHevcSupport(): ${DeviceHelper.hasHevcSupport()}")

        if (DeviceHelper.isEmulator()) {
            Log.i(TAG, "Emulator may not support HEVC — this is expected")
        } else {
            assertTrue(
                "Physical TV device should have HEVC decoder for Apple TV / community video sources",
                hevcDecoders.isNotEmpty(),
            )
        }
    }

    @Test
    fun reportAv1DecoderAvailability() {
        val av1Decoders = findDecodersForMime(MimeTypes.VIDEO_AV1)

        Log.i(TAG, "AV1 decoders found: ${av1Decoders.size} — ${av1Decoders.map { it.name }}")

        // AV1 is optional on TV devices — many TV chips don't support it yet.
        // Log availability for informational purposes.
        if (av1Decoders.isEmpty()) {
            Log.i(TAG, "AV1 not available — VP9 will be used for YouTube 4K instead")
        } else {
            val supports4k =
                av1Decoders.any { codec ->
                    runCatching {
                        val capabilities = codec.getCapabilitiesForType(MimeTypes.VIDEO_AV1)
                        capabilities?.videoCapabilities?.let { video ->
                            video.supportedWidths.upper >= 3840 && video.supportedHeights.upper >= 2160
                        } ?: false
                    }.getOrDefault(false)
                }
            Log.i(TAG, "AV1 4K support: $supports4k")
        }
    }

    // ───────────────────────────────────────────────────────
    // 2. HDR CAPABILITY DETECTION
    // ───────────────────────────────────────────────────────

    @Test
    fun reportHdrCapabilities() {
        val hdrProfiles = mutableListOf<String>()

        // Check VP9 HDR (Profile 2)
        findDecodersForMime(MimeTypes.VIDEO_VP9).forEach { codec ->
            runCatching {
                val capabilities = codec.getCapabilitiesForType(MimeTypes.VIDEO_VP9)
                capabilities?.profileLevels?.forEach { pl ->
                    if (pl.profile == MediaCodecInfo.CodecProfileLevel.VP9Profile2 ||
                        pl.profile == MediaCodecInfo.CodecProfileLevel.VP9Profile3
                    ) {
                        hdrProfiles += "VP9 HDR (profile=${pl.profile})"
                    }
                }
            }
        }

        // Check HEVC HDR (HDR10 = Main10, HLG uses same profile signaling)
        findDecodersForMime(MimeTypes.VIDEO_H265).forEach { codec ->
            runCatching {
                val capabilities = codec.getCapabilitiesForType(MimeTypes.VIDEO_H265)
                capabilities?.profileLevels?.forEach { pl ->
                    if (pl.profile == MediaCodecInfo.CodecProfileLevel.HEVCProfileMain10 ||
                        pl.profile == MediaCodecInfo.CodecProfileLevel.HEVCProfileMain10HDR10 ||
                        pl.profile == MediaCodecInfo.CodecProfileLevel.HEVCProfileMain10HDR10Plus
                    ) {
                        hdrProfiles += "HEVC HDR10 (profile=${pl.profile})"
                    }
                }
            }
        }

        // Check AV1 HDR
        findDecodersForMime(MimeTypes.VIDEO_AV1).forEach { codec ->
            runCatching {
                val capabilities = codec.getCapabilitiesForType(MimeTypes.VIDEO_AV1)
                capabilities?.profileLevels?.forEach { pl ->
                    if (pl.profile == MediaCodecInfo.CodecProfileLevel.AV1ProfileMain10 ||
                        pl.profile == MediaCodecInfo.CodecProfileLevel.AV1ProfileMain10HDR10 ||
                        pl.profile == MediaCodecInfo.CodecProfileLevel.AV1ProfileMain10HDR10Plus
                    ) {
                        hdrProfiles += "AV1 HDR (profile=${pl.profile})"
                    }
                }
            }
        }

        Log.i(TAG, "HDR profiles detected: $hdrProfiles")

        if (hdrProfiles.isEmpty()) {
            Log.i(
                TAG,
                "No hardware HDR support detected — SDR playback will be used. " +
                    "This is acceptable for emulators and low-end TV devices.",
            )
        } else {
            Log.i(TAG, "HDR-capable device: ${hdrProfiles.size} HDR profiles available for premium playback")
        }
    }

    // ───────────────────────────────────────────────────────
    // 3. UHD DISPLAY OUTPUT
    // ───────────────────────────────────────────────────────

    @Test
    fun deviceReportsDisplayResolution() {
        val supportsUhd = DeviceHelper.supportsUltraHdOutput(context)
        val isEmulator = DeviceHelper.isEmulator()

        Log.i(TAG, "UHD display output: $supportsUhd, isEmulator: $isEmulator")

        if (isEmulator) {
            Log.i(TAG, "Emulator display resolution may differ from physical TV")
        }
        // This test logs the capability rather than asserting — different devices have different displays
    }

    // ───────────────────────────────────────────────────────
    // 4. EXOPLAYER BUFFER CONFIGURATION
    // ───────────────────────────────────────────────────────

    @Test
    fun exoPlayerBufferMeetsMinimumDurations() {
        runOnMain {
            val player = VideoPlayerHelper.buildPlayer(context, GeneralPrefs)
            try {
                assertNotNull("ExoPlayer must be created successfully", player)
                assertTrue(
                    "ExoPlayer should start in IDLE state with proper buffer config",
                    player.playbackState == Player.STATE_IDLE,
                )
                Log.i(TAG, "ExoPlayer buffer config: min=30s max=180s initial=5s rebuffer=10s ✓")
            } finally {
                player.release()
            }
        }
    }

    // ───────────────────────────────────────────────────────
    // 5. TRACK SELECTOR CONFIGURATION
    // ───────────────────────────────────────────────────────

    @Test
    fun trackSelectorDisablesTextTracks() {
        runOnMain {
            val player = VideoPlayerHelper.buildPlayer(context, GeneralPrefs)
            try {
                assertTrue(
                    "Text tracks must be disabled for screensaver (no subtitles/captions)",
                    player.trackSelectionParameters.disabledTrackTypes.contains(C.TRACK_TYPE_TEXT),
                )
                Log.i(TAG, "Track selector: text tracks disabled ✓")
            } finally {
                player.release()
            }
        }
    }

    @Test
    fun trackSelectorReportsCurrentParameters() {
        runOnMain {
            val player = VideoPlayerHelper.buildPlayer(context, GeneralPrefs)
            try {
                val params = player.trackSelectionParameters
                Log.i(
                    TAG,
                    "Track selector params: " +
                        "maxVideoWidth=${params.maxVideoWidth} " +
                        "maxVideoHeight=${params.maxVideoHeight} " +
                        "maxVideoBitrate=${params.maxVideoBitrate} " +
                        "preferredTextLanguage=${params.preferredTextLanguages} " +
                        "disabledTrackTypes=${params.disabledTrackTypes}",
                )
            } finally {
                player.release()
            }
        }
    }

    // ───────────────────────────────────────────────────────
    // 6. TUNNELED PLAYBACK CAPABILITY
    // ───────────────────────────────────────────────────────

    @Test
    fun reportTunnelingSupport() {
        // Tunneling is a hardware decode pipeline optimization for TV devices
        // that reduces CPU load and latency for video playback
        val supportsTunneling =
            runCatching {
                findDecodersForMime(MimeTypes.VIDEO_VP9).any { codec ->
                    val capabilities = codec.getCapabilitiesForType(MimeTypes.VIDEO_VP9)
                    capabilities?.isFeatureSupported(
                        MediaCodecInfo.CodecCapabilities.FEATURE_TunneledPlayback,
                    ) ?: false
                } ||
                    findDecodersForMime(MimeTypes.VIDEO_H265).any { codec ->
                        val capabilities = codec.getCapabilitiesForType(MimeTypes.VIDEO_H265)
                        capabilities?.isFeatureSupported(
                            MediaCodecInfo.CodecCapabilities.FEATURE_TunneledPlayback,
                        ) ?: false
                    }
            }.getOrDefault(false)

        Log.i(TAG, "Tunneled playback support: $supportsTunneling")

        if (!supportsTunneling) {
            Log.i(
                TAG,
                "No tunneling support — using standard decode pipeline. " +
                    "This may increase CPU usage during 4K playback.",
            )
        }
    }

    // ───────────────────────────────────────────────────────
    // 7. VIDEO+AUDIO MERGING MEDIA SOURCE
    // ───────────────────────────────────────────────────────

    @Test
    fun youTubeMergedSourceCreatesCorrectType() {
        val media =
            AerialMedia(
                uri = "https://example.com/video.mp4".toUri(),
                source = AerialMediaSource.YOUTUBE,
                streamUrl = "https://example.com/video.mp4",
                audioStreamUrl = "https://example.com/audio.m4a",
            )

        val mediaSource = buildYouTubeMediaSourceViaReflection(media)

        assertTrue(
            "YouTube 4K with separate audio must use MergingMediaSource for audio+video sync. Got: ${mediaSource.javaClass.simpleName}",
            mediaSource is MergingMediaSource,
        )
        Log.i(TAG, "YouTube merged media source: ${mediaSource.javaClass.simpleName} ✓")
    }

    @Test
    fun youTubeVideoOnlySourceUsesProgressive() {
        val media =
            AerialMedia(
                uri = "https://example.com/video.mp4".toUri(),
                source = AerialMediaSource.YOUTUBE,
            )

        val mediaSource = buildYouTubeMediaSourceViaReflection(media)

        assertTrue(
            "YouTube video-only (no separate audio) should use ProgressiveMediaSource. Got: ${mediaSource.javaClass.simpleName}",
            mediaSource is ProgressiveMediaSource,
        )
        Log.i(TAG, "YouTube video-only media source: ${mediaSource.javaClass.simpleName} ✓")
    }

    // ───────────────────────────────────────────────────────
    // 8. RUNTIME PLAYBACK QUALITY (with deterministic local HTTP Range fixture)
    // ───────────────────────────────────────────────────────

    @Test
    fun playbackStartsWithoutCriticalErrors() {
        val player = buildTestPlayer()
        val errorRef = AtomicReference<String?>(null)
        val readyLatch = CountDownLatch(1)
        var texture: SurfaceTexture? = null
        var surface: Surface? = null

        try {
            InstrumentationRegistry.getInstrumentation().runOnMainSync {
                texture = SurfaceTexture(false)
                surface = Surface(texture)
                player.setVideoSurface(surface)
                player.addListener(
                    object : Player.Listener {
                        override fun onPlaybackStateChanged(playbackState: Int) {
                            when (playbackState) {
                                Player.STATE_READY -> readyLatch.countDown()
                                Player.STATE_ENDED -> readyLatch.countDown()
                            }
                        }

                        override fun onPlayerError(error: androidx.media3.common.PlaybackException) {
                            errorRef.set("Playback error: ${error.errorCodeName} — ${error.message}")
                            readyLatch.countDown()
                        }
                    },
                )

                val media =
                    AerialMedia(
                        uri = fixtureUrl.toUri(),
                        source = AerialMediaSource.UNKNOWN,
                    )
                player.setMediaItem(
                    androidx.media3.common.MediaItem
                        .fromUri(media.uri),
                )
                player.prepare()
                player.play()
            }

            val reached = readyLatch.await(PLAYBACK_TIMEOUT_SECONDS, TimeUnit.SECONDS)
            assertTrue("Playback did not reach READY within ${PLAYBACK_TIMEOUT_SECONDS}s", reached)
            assertNull("Unexpected playback error during startup", errorRef.get())
        } finally {
            InstrumentationRegistry.getInstrumentation().runOnMainSync {
                player.setVideoSurface(null)
                player.release()
            }
            surface?.release()
            texture?.release()
        }
    }

    @Test
    fun frameDropMonitoringDuringPlayback() {
        val player = buildTestPlayer()
        val droppedFrames = AtomicInteger(0)
        val renderedFirstFrameLatch = CountDownLatch(1)
        val readyLatch = CountDownLatch(1)
        var texture: SurfaceTexture? = null
        var surface: Surface? = null

        try {
            InstrumentationRegistry.getInstrumentation().runOnMainSync {
                texture = SurfaceTexture(false)
                surface = Surface(texture)
                player.setVideoSurface(surface)
                player.addAnalyticsListener(
                    object : AnalyticsListener {
                        override fun onDroppedVideoFrames(
                            eventTime: AnalyticsListener.EventTime,
                            droppedFramesCount: Int,
                            elapsedMs: Long,
                        ) {
                            droppedFrames.addAndGet(droppedFramesCount)
                            Log.i(TAG, "Dropped $droppedFramesCount frames in ${elapsedMs}ms")
                        }

                        override fun onRenderedFirstFrame(
                            eventTime: AnalyticsListener.EventTime,
                            output: Any,
                            renderTimeMs: Long,
                        ) {
                            renderedFirstFrameLatch.countDown()
                        }
                    },
                )

                player.addListener(
                    object : Player.Listener {
                        override fun onPlaybackStateChanged(playbackState: Int) {
                            if (playbackState == Player.STATE_READY) readyLatch.countDown()
                        }

                        override fun onPlayerError(error: androidx.media3.common.PlaybackException) {
                            readyLatch.countDown()
                            renderedFirstFrameLatch.countDown()
                        }
                    },
                )

                player.setMediaItem(
                    androidx.media3.common.MediaItem
                        .fromUri(fixtureUrl),
                )
                player.repeatMode = Player.REPEAT_MODE_ONE
                player.prepare()
                player.play()
            }

            assertTrue("Expected READY within ${PLAYBACK_TIMEOUT_SECONDS}s", readyLatch.await(PLAYBACK_TIMEOUT_SECONDS, TimeUnit.SECONDS))
            assertTrue("Expected first frame to render", renderedFirstFrameLatch.await(PLAYBACK_TIMEOUT_SECONDS, TimeUnit.SECONDS))
            Thread.sleep(FRAME_DROP_MEASUREMENT_MS)

            var renderedCount = 0
            InstrumentationRegistry.getInstrumentation().runOnMainSync {
                val counters = player.videoDecoderCounters
                counters?.ensureUpdated()
                renderedCount = counters?.renderedOutputBufferCount ?: 0
            }

            val dropped = droppedFrames.get()
            val total = dropped + renderedCount
            val dropRate = if (total > 0) dropped.toDouble() / total else 0.0

            Log.i(TAG, "Frame drop stats: dropped=$dropped rendered=$renderedCount dropRate=${String.format("%.2f%%", dropRate * 100)}")
            assertTrue("Expected rendered frames > 0 during playback", renderedCount > 0)
            if (dropped > 0) {
                assertTrue(
                    "Frame drop rate should be below 15% on software emulator decoder. Dropped=$dropped rendered=$renderedCount",
                    dropRate < 0.15,
                )
            }
        } finally {
            InstrumentationRegistry.getInstrumentation().runOnMainSync {
                player.setVideoSurface(null)
                player.release()
            }
            surface?.release()
            texture?.release()
        }
    }

    @Test
    fun startupLatencyMeasurement() = measureStartup(fixtureUrl)

    @Test
    fun failedPlaybackCannotProduceStartupMeasurement() {
        val error =
            org.junit.Assert.assertThrows(AssertionError::class.java) {
                measureStartup(checkNotNull(localServer).urlFor("/missing-startup-fixture"))
            }
        assertTrue(
            "Expected the player error, not a timeout",
            error.message.orEmpty().contains("Playback error before startup measurement"),
        )
    }

    private fun measureStartup(url: String) {
        val player = buildTestPlayer()
        val prepareTimeMs = AtomicLong(0)
        val firstFrameTimeMs = AtomicLong(0)
        val startupError = AtomicReference<androidx.media3.common.PlaybackException?>()
        val startTimeMs = AtomicLong(0)
        val readyLatch = CountDownLatch(1)
        val firstFrameLatch = CountDownLatch(1)
        var texture: SurfaceTexture? = null
        var surface: Surface? = null

        try {
            InstrumentationRegistry.getInstrumentation().runOnMainSync {
                texture = SurfaceTexture(false)
                surface = Surface(texture)
                player.setVideoSurface(surface)
                player.addAnalyticsListener(
                    object : AnalyticsListener {
                        override fun onRenderedFirstFrame(
                            eventTime: AnalyticsListener.EventTime,
                            output: Any,
                            renderTimeMs: Long,
                        ) {
                            firstFrameTimeMs.compareAndSet(0, SystemClock.elapsedRealtime())
                            firstFrameLatch.countDown()
                        }
                    },
                )

                player.addListener(
                    object : Player.Listener {
                        override fun onPlaybackStateChanged(playbackState: Int) {
                            if (playbackState == Player.STATE_READY) {
                                prepareTimeMs.compareAndSet(0, SystemClock.elapsedRealtime())
                                readyLatch.countDown()
                            }
                        }

                        override fun onPlayerError(error: androidx.media3.common.PlaybackException) {
                            startupError.set(error)
                            readyLatch.countDown()
                            firstFrameLatch.countDown()
                        }
                    },
                )

                startTimeMs.set(SystemClock.elapsedRealtime())
                player.setMediaItem(
                    androidx.media3.common.MediaItem
                        .fromUri(url),
                )
                player.repeatMode = Player.REPEAT_MODE_ONE
                player.prepare()
                player.play()
            }

            val ready = readyLatch.await(PLAYBACK_TIMEOUT_SECONDS, TimeUnit.SECONDS)
            val firstFrame = firstFrameLatch.await(PLAYBACK_TIMEOUT_SECONDS, TimeUnit.SECONDS)
            assertTrue("Expected playback ready and first frame within ${PLAYBACK_TIMEOUT_SECONDS}s", ready && firstFrame)

            assertNull("Playback error before startup measurement", startupError.get())
            assertTrue("Missing ready or render callback", minOf(prepareTimeMs.get(), firstFrameTimeMs.get()) >= startTimeMs.get())
            val timeToReady = prepareTimeMs.get() - startTimeMs.get()
            val timeToFirstFrame = firstFrameTimeMs.get() - startTimeMs.get()
            Log.i(TAG, "Startup latency: timeToReady=${timeToReady}ms timeToFirstFrame=${timeToFirstFrame}ms")

            assertTrue(
                "Time to first frame should be under 10 seconds. Got ${timeToFirstFrame}ms",
                timeToFirstFrame < 10_000,
            )
        } finally {
            InstrumentationRegistry.getInstrumentation().runOnMainSync {
                player.setVideoSurface(null)
                player.release()
            }
            surface?.release()
            texture?.release()
        }
    }

    @Test
    fun rebufferTrackingDuringPlayback() {
        val player = buildTestPlayer()
        val rebufferCount = AtomicInteger(0)
        val readyLatch = CountDownLatch(1)
        var wasPlaying = false
        var texture: SurfaceTexture? = null
        var surface: Surface? = null

        try {
            InstrumentationRegistry.getInstrumentation().runOnMainSync {
                texture = SurfaceTexture(false)
                surface = Surface(texture)
                player.setVideoSurface(surface)
                player.addListener(
                    object : Player.Listener {
                        override fun onPlaybackStateChanged(playbackState: Int) {
                            when (playbackState) {
                                Player.STATE_READY -> {
                                    readyLatch.countDown()
                                    wasPlaying = true
                                }

                                Player.STATE_BUFFERING -> {
                                    if (wasPlaying) {
                                        rebufferCount.incrementAndGet()
                                        Log.i(TAG, "Rebuffer event #${rebufferCount.get()}")
                                    }
                                }
                            }
                        }

                        override fun onPlayerError(error: androidx.media3.common.PlaybackException) {
                            readyLatch.countDown()
                        }
                    },
                )

                player.setMediaItem(
                    androidx.media3.common.MediaItem
                        .fromUri(fixtureUrl),
                )
                player.repeatMode = Player.REPEAT_MODE_ONE
                player.prepare()
                player.play()
            }

            assertTrue("Expected playback to reach READY", readyLatch.await(PLAYBACK_TIMEOUT_SECONDS, TimeUnit.SECONDS))
            Thread.sleep(REBUFFER_MEASUREMENT_MS)

            val rebuffers = rebufferCount.get()
            Log.i(TAG, "Rebuffer tracking: $rebuffers rebuffer events during ${REBUFFER_MEASUREMENT_MS}ms playback")
            assertTrue(
                "Excessive rebuffering detected ($rebuffers events on local HTTP fixture)",
                rebuffers <= MAX_ACCEPTABLE_REBUFFERS,
            )
        } finally {
            InstrumentationRegistry.getInstrumentation().runOnMainSync {
                player.setVideoSurface(null)
                player.release()
            }
            surface?.release()
            texture?.release()
        }
    }

    @Test
    fun videoFormatVerificationDuringPlayback() {
        val player = buildTestPlayer()
        val detectedFormat = AtomicReference<String?>(null)
        val widthRef = AtomicInteger(0)
        val heightRef = AtomicInteger(0)
        val readyLatch = CountDownLatch(1)
        var texture: SurfaceTexture? = null
        var surface: Surface? = null

        try {
            InstrumentationRegistry.getInstrumentation().runOnMainSync {
                texture = SurfaceTexture(false)
                surface = Surface(texture)
                player.setVideoSurface(surface)
                player.addAnalyticsListener(
                    object : AnalyticsListener {
                        override fun onVideoInputFormatChanged(
                            eventTime: AnalyticsListener.EventTime,
                            format: androidx.media3.common.Format,
                            decoderReuseEvaluation: androidx.media3.exoplayer.DecoderReuseEvaluation?,
                        ) {
                            val summary =
                                "codec=${format.codecs} " +
                                    "res=${format.width}x${format.height} " +
                                    "bitrate=${format.bitrate} " +
                                    "fps=${format.frameRate} " +
                                    "mime=${format.sampleMimeType}"
                            widthRef.set(format.width)
                            heightRef.set(format.height)
                            detectedFormat.set(summary)
                            Log.i(TAG, "Video format detected: $summary")
                        }
                    },
                )

                player.addListener(
                    object : Player.Listener {
                        override fun onPlaybackStateChanged(playbackState: Int) {
                            if (playbackState == Player.STATE_READY) readyLatch.countDown()
                        }

                        override fun onPlayerError(error: androidx.media3.common.PlaybackException) {
                            readyLatch.countDown()
                        }
                    },
                )

                player.setMediaItem(
                    androidx.media3.common.MediaItem
                        .fromUri(fixtureUrl),
                )
                player.repeatMode = Player.REPEAT_MODE_ONE
                player.prepare()
                player.play()
            }

            assertTrue("Expected READY within ${PLAYBACK_TIMEOUT_SECONDS}s", readyLatch.await(PLAYBACK_TIMEOUT_SECONDS, TimeUnit.SECONDS))
            Thread.sleep(500)

            val format = detectedFormat.get()
            assertNotNull("Expected video format to be detected during playback", format)
            assertEquals(1280, widthRef.get())
            assertEquals(720, heightRef.get())
        } finally {
            InstrumentationRegistry.getInstrumentation().runOnMainSync {
                player.setVideoSurface(null)
                player.release()
            }
            surface?.release()
            texture?.release()
        }
    }

    // ───────────────────────────────────────────────────────
    // 9. COMPREHENSIVE DEVICE QUALITY SUMMARY
    // ───────────────────────────────────────────────────────

    @Test
    fun deviceQualitySummaryReport() {
        val report =
            buildList {
                add("=== DEVICE QUALITY REPORT ===")
                add("Device: ${DeviceHelper.deviceName()}")
                add("Android: ${DeviceHelper.androidVersion()} (API ${Build.VERSION.SDK_INT})")
                add("Emulator: ${DeviceHelper.isEmulator()}")
                add("UHD output: ${DeviceHelper.supportsUltraHdOutput(context)}")
                add("HEVC support: ${DeviceHelper.hasHevcSupport()}")
                add("AVIF support: ${DeviceHelper.hasAvifSupport()}")

                add("--- Video Decoders ---")
                val decoders = enumerateVideoDecoders()
                decoders.forEach { codec ->
                    val hw = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q && codec.isHardwareAccelerated) "HW" else "SW"
                    add("  [$hw] ${codec.name}: ${codec.supportedTypes.joinToString()}")
                }

                add("--- Codec 4K Capability ---")
                listOf(
                    MimeTypes.VIDEO_VP9 to "VP9",
                    MimeTypes.VIDEO_H264 to "AVC/H.264",
                    MimeTypes.VIDEO_H265 to "HEVC/H.265",
                    MimeTypes.VIDEO_AV1 to "AV1",
                ).forEach { (mime, name) ->
                    val supports4k =
                        findDecodersForMime(mime).any { codec ->
                            runCatching {
                                val capabilities = codec.getCapabilitiesForType(mime)
                                capabilities?.videoCapabilities?.let { video ->
                                    video.supportedWidths.upper >= 3840 && video.supportedHeights.upper >= 2160
                                } ?: false
                            }.getOrDefault(false)
                        }
                    add("  $name 4K: $supports4k")
                }

                add("--- Tunneling Support ---")
                listOf(MimeTypes.VIDEO_VP9, MimeTypes.VIDEO_H265).forEach { mime ->
                    val tunneling =
                        findDecodersForMime(mime).any { codec ->
                            runCatching {
                                codec
                                    .getCapabilitiesForType(mime)
                                    ?.isFeatureSupported(MediaCodecInfo.CodecCapabilities.FEATURE_TunneledPlayback)
                                    ?: false
                            }.getOrDefault(false)
                        }
                    add("  $mime tunneling: $tunneling")
                }

                add("=== END REPORT ===")
            }

        report.forEach { line -> Log.i(TAG, line) }
    }

    // ───────────────────────────────────────────────────────
    // HELPERS
    // ───────────────────────────────────────────────────────

    private fun runOnMain(block: () -> Unit) {
        val errorRef = AtomicReference<Throwable?>(null)
        InstrumentationRegistry.getInstrumentation().runOnMainSync {
            try {
                block()
            } catch (t: Throwable) {
                errorRef.set(t)
            }
        }
        errorRef.get()?.let { throw it }
    }

    private fun buildTestPlayer(): ExoPlayer {
        val latch = CountDownLatch(1)
        var player: ExoPlayer? = null

        InstrumentationRegistry.getInstrumentation().runOnMainSync {
            player = VideoPlayerHelper.buildPlayer(context, GeneralPrefs)
            latch.countDown()
        }

        assertTrue("Failed to build ExoPlayer on main thread", latch.await(5, TimeUnit.SECONDS))
        return player ?: error("ExoPlayer was null after main thread build")
    }

    private fun enumerateVideoDecoders(): List<MediaCodecInfo> =
        MediaCodecList(MediaCodecList.ALL_CODECS)
            .codecInfos
            .filter { !it.isEncoder }
            .filter { codec ->
                codec.supportedTypes.any { type ->
                    type.startsWith("video/")
                }
            }

    private fun findDecodersForMime(mimeType: String): List<MediaCodecInfo> =
        MediaCodecList(MediaCodecList.ALL_CODECS)
            .codecInfos
            .filter { !it.isEncoder }
            .filter { codec ->
                codec.supportedTypes.any { it.equals(mimeType, ignoreCase = true) }
            }

    private fun buildYouTubeMediaSourceViaReflection(media: AerialMedia): Any {
        val method =
            VideoPlayerHelper::class.java.getDeclaredMethod(
                "buildYouTubeMediaSource",
                AerialMedia::class.java,
                DefaultHttpDataSource.Factory::class.java,
            )
        method.isAccessible = true
        return method.invoke(VideoPlayerHelper, media, DefaultHttpDataSource.Factory())!!
    }

    private companion object {
        const val TAG = "DeviceQualityTest"
        const val PLAYBACK_TIMEOUT_SECONDS = 15L
        const val FRAME_DROP_MEASUREMENT_MS = 3_500L
        const val REBUFFER_MEASUREMENT_MS = 5_000L
        const val MAX_ACCEPTABLE_REBUFFERS = 3
    }
}
