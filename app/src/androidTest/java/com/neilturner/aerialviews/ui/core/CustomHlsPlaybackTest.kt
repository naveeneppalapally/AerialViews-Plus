package com.neilturner.aerialviews.ui.core

import android.graphics.SurfaceTexture
import android.os.SystemClock
import android.util.Log
import android.view.Surface
import androidx.core.content.edit
import androidx.core.net.toUri
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.Timeline
import androidx.media3.exoplayer.ExoPlayer
import androidx.preference.PreferenceManager
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.enums.LimitLongerVideos
import com.neilturner.aerialviews.models.prefs.CustomFeedPrefs
import com.neilturner.aerialviews.models.prefs.GeneralPrefs
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.providers.youtube.YouTubeCacheDatabase
import com.neilturner.aerialviews.testing.LocalRangeMediaServer
import com.neilturner.aerialviews.testing.ScreenControllerProbe
import com.neilturner.aerialviews.testing.YouTubeInstrumentationFixtures
import com.neilturner.aerialviews.ui.screensaver.TestActivity
import com.neilturner.aerialviews.utils.PlaybackMetrics
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.nio.ByteBuffer
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicReference

// Exercise production source construction, Media3's HLS parser, HTTP reads and a real H.264
// decoder. All locations, including playlist child URIs, resolve to one loopback origin.
@RunWith(AndroidJUnit4::class)
class CustomHlsPlaybackTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val context = instrumentation.targetContext
    private val server = LocalRangeMediaServer()
    private lateinit var directory: File
    private lateinit var surface: Surface
    private lateinit var texture: SurfaceTexture
    private lateinit var player: ExoPlayer
    private var oldAudio = false

    @Before
    fun setUp() {
        directory = File(context.cacheDir, "hls-test-${System.nanoTime()}").apply { check(mkdir()) }
        server.start()
        val fixture = LocalRangeMediaServer.copyTestAsset(instrumentation.context, directory, "fixture-dash-video.mp4")
        val data = fixture.readBytes()
        // Split the existing fragmented test MP4 at its first movie fragment. No extra APK asset.
        var offset = 0
        while (offset + 8 <= data.size && String(data, offset + 4, 4, Charsets.US_ASCII) != "moof") {
            val size = ByteBuffer.wrap(data, offset, 4).int
            check(size in 8..(data.size - offset))
            offset += size
        }
        check(offset in 8..(data.size - 8))

        fun register(
            name: String,
            bytes: ByteArray,
        ) {
            val file = File(directory, name).apply { writeBytes(bytes) }
            server.registerFile("/$name", file, "video/mp4")
        }
        register("init.mp4", data.copyOfRange(0, offset))
        register("clip.m4s", data.copyOfRange(offset, data.size))
        server.registerFile("/control.mp4", fixture)
        instrumentation.runOnMainSync {
            oldAudio = GeneralPrefs.alwaysProvideAudioTrack
            GeneralPrefs.alwaysProvideAudioTrack = false
            texture = SurfaceTexture(false)
            surface = Surface(texture)
            player = ExoPlayer.Builder(context).build()
            player.setVideoSurface(surface)
        }
    }

    @After
    fun tearDown() {
        instrumentation.runOnMainSync {
            if (::player.isInitialized) player.release()
            if (::surface.isInitialized) surface.release()
            if (::texture.isInitialized) texture.release()
            GeneralPrefs.alwaysProvideAudioTrack = oldAudio
        }
        server.stop()
        if (::directory.isInitialized) directory.deleteRecursively()
    }

    private fun manifest(
        live: Boolean,
        segment: String = "clip.m4s",
    ) {
        val text =
            buildString {
                appendLine("#EXTM3U")
                appendLine("#EXT-X-VERSION:7")
                appendLine("#EXT-X-TARGETDURATION:4")
                appendLine("#EXT-X-MEDIA-SEQUENCE:0")
                appendLine("#EXT-X-MAP:URI=\"init.mp4\"")
                repeat(if (live) 4 else 1) {
                    if (it > 0) appendLine("#EXT-X-DISCONTINUITY")
                    appendLine("#EXTINF:4.0,")
                    appendLine(segment)
                }
                if (!live) appendLine("#EXT-X-ENDLIST")
            }
        val file = File(directory, "test.m3u8").apply { writeText(text) }
        server.registerFile("/test.m3u8", file, "application/vnd.apple.mpegurl")
    }

    private class Signals : Player.Listener {
        val frameOrError = CountDownLatch(1)
        val endedOrError = CountDownLatch(1)
        val error = AtomicReference<PlaybackException?>()

        override fun onRenderedFirstFrame() = frameOrError.countDown()

        override fun onPlayerError(error: PlaybackException) {
            this.error.set(error)
            frameOrError.countDown()
            endedOrError.countDown()
        }

        override fun onPlaybackStateChanged(playbackState: Int) {
            if (playbackState == Player.STATE_ENDED) endedOrError.countDown()
        }

        fun requireFrame() {
            assertTrue("No decoder frame or failure", frameOrError.await(20, TimeUnit.SECONDS))
            error.get()?.let { throw AssertionError("Media3 playback failed", it) }
        }
    }

    private fun play(media: AerialMedia): Signals {
        val signals = Signals()
        instrumentation.runOnMainSync {
            player.addListener(signals)
            VideoPlayerHelper.setupMediaSource(context, player, media)
            player.prepare()
            player.play()
        }
        return signals
    }

    private fun item(
        path: String,
        source: AerialMediaSource,
    ) = AerialMedia(server.urlFor(path).toUri(), source = source)

    @Test
    fun finitePlaylistFromCustomFeedRendersAndActuallyEnds() {
        manifest(live = false)
        val signals = play(item("/test.m3u8?mode=fixture", AerialMediaSource.CUSTOM))
        signals.requireFrame()
        assertTrue(signals.endedOrError.await(12, TimeUnit.SECONDS))
        signals.error.get()?.let { throw AssertionError(it) }
        assertTrue(server.recordedRequests().any { it.path == "/clip.m4s" })
        instrumentation.runOnMainSync {
            assertEquals(Player.STATE_ENDED, player.playbackState)
            assertTrue("Expected real media progression", player.currentPosition >= 3_500)
        }
    }

    @Test
    fun movingLiveWindowIsNotAFinishBoundaryAndCanSwitchToFinitePlayback() {
        manifest(live = true)
        instrumentation.runOnMainSync { GeneralPrefs.alwaysProvideAudioTrack = true }
        val live = item("/test.m3u8", AerialMediaSource.HLS)
        val liveSignals = play(live)
        liveSignals.requireFrame()
        instrumentation.runOnMainSync {
            assertTrue(player.isCurrentMediaItemLive && player.isCurrentMediaItemDynamic)
            assertTrue("Expected a nonempty live window, not a clip duration", player.duration > 0L)
            val previousSeconds = GeneralPrefs.maxVideoLength
            val previousMode = GeneralPrefs.limitLongerVideos
            try {
                GeneralPrefs.maxVideoLength = "0"
                assertEquals(0L to 0L, VideoPlayerHelper.calculatePlaybackParameters(player, live, GeneralPrefs))
                GeneralPrefs.maxVideoLength = "10"
                GeneralPrefs.limitLongerVideos = LimitLongerVideos.LIMIT
                assertEquals(0L to 10_000L, VideoPlayerHelper.calculatePlaybackParameters(player, live, GeneralPrefs))
                GeneralPrefs.limitLongerVideos = LimitLongerVideos.IGNORE
                assertEquals(0L to 0L, VideoPlayerHelper.calculatePlaybackParameters(player, live, GeneralPrefs))
            } finally {
                GeneralPrefs.maxVideoLength = previousSeconds
                GeneralPrefs.limitLongerVideos = previousMode
            }
            player.removeListener(liveSignals)
        }
        // Explicit next/source selection still works; the window itself must not advance the item.
        val control = play(item("/control.mp4", AerialMediaSource.CUSTOM))
        control.requireFrame()
        assertTrue(server.recordedRequests().any { it.path == "/control.mp4" })
    }

    // Each playlist reload drops a segment and adds a new one. Repeated local fMP4 bytes
    // restart at timestamp zero, so assign a matching discontinuity sequence to each window.
    private fun registerFourSecondWindows() {
        val manifests =
            (0..12).map { first ->
                val text =
                    buildString {
                        appendLine("#EXTM3U")
                        appendLine("#EXT-X-VERSION:7")
                        appendLine("#EXT-X-TARGETDURATION:4")
                        appendLine("#EXT-X-MEDIA-SEQUENCE:$first")
                        appendLine("#EXT-X-DISCONTINUITY-SEQUENCE:$first")
                        appendLine("#EXT-X-MAP:URI=\"init.mp4\"")
                        repeat(8) { offset ->
                            if (offset > 0) appendLine("#EXT-X-DISCONTINUITY")
                            appendLine("#EXTINF:4.0,")
                            appendLine("clip.m4s?sequence=${first + offset}")
                        }
                    }
                val manifest = File(directory, "window-$first.m3u8").apply { writeText(text) }
                LocalRangeMediaServer.RouteBehavior.ServeFile(manifest, "application/vnd.apple.mpegurl")
            }
        server.registerBehavior("/a-live.m3u8", LocalRangeMediaServer.RouteBehavior.Sequence(manifests))
    }

    // Real contiguous H.264 samples with unique decode times, not a repeated fragment.
    // The server exposes a 35 s window (20 s default position, 15 s live offset).
    // Advance one 5 s segment by monotonic time, never by HTTP request count.
    private fun registerFiveSecondWindows() {
        val assets = instrumentation.context.assets
        val index = assets.open("live5s/all.m3u8").bufferedReader().use { it.readLines() }
        val init = index.single { it.startsWith("#EXT-X-MAP:") }
        val ranges = index.filter { it.startsWith("#EXT-X-BYTERANGE:") }
        require(index.count { it == "#EXTINF:5.000000," } == ranges.size)
        val media = LocalRangeMediaServer.copyTestAsset(instrumentation.context, directory, "live5s/clip.m4s", "five-second.mp4")
        server.registerFile("/clip.m4s", media, "video/mp4")
        val windows =
            ranges.windowed(7).mapIndexed { first, segments ->
                val playlist =
                    buildString {
                        appendLine("#EXTM3U")
                        appendLine("#EXT-X-VERSION:7")
                        appendLine("#EXT-X-TARGETDURATION:5")
                        appendLine("#EXT-X-MEDIA-SEQUENCE:$first")
                        appendLine("#EXT-X-INDEPENDENT-SEGMENTS")
                        appendLine(init)
                        segments.forEachIndexed { offset, range ->
                            appendLine("#EXTINF:5.0,")
                            appendLine(range)
                            appendLine("clip.m4s?sequence=${first + offset}")
                        }
                    }
                val file = File(directory, "five-$first.m3u8").apply { writeText(playlist) }
                LocalRangeMediaServer.RouteBehavior.ServeFile(file, "application/vnd.apple.mpegurl")
            }
        val epoch = SystemClock.elapsedRealtime()
        server.registerBehavior(
            "/a-live.m3u8",
            LocalRangeMediaServer.RouteBehavior.LivePlaylist {
                windows.getOrNull(((SystemClock.elapsedRealtime() - epoch) / 5_000L).toInt())
            },
        )
    }

    private fun withLivePlaylist(
        maxSeconds: String,
        registerWindows: () -> Unit = ::registerFourSecondWindows,
        verify: (ActivityScenario<TestActivity>, ScreenController, AtomicInteger) -> Unit,
    ) {
        registerWindows()
        val csv =
            File(directory, "sources.csv").apply {
                writeText("${server.urlFor("/a-live.m3u8")},A Live\n${server.urlFor("/control.mp4")},B Finite\n")
            }
        server.registerFile("/sources.csv", csv)
        val prefs = PreferenceManager.getDefaultSharedPreferences(context)
        val db = YouTubeCacheDatabase.getInstance(context)
        YouTubeInstrumentationFixtures.resetAppState(context, db, prefs)
        try {
            YouTubeInstrumentationFixtures.configureYouTubeOnlyPlayback(context, prefs)
            prefs.edit(commit = true) { putString("source_mode", "mixed") }
            YouTubeVideoPrefs.enabled = false
            CustomFeedPrefs.enabled = true
            CustomFeedPrefs.urls = server.urlFor("/sources.csv")
            CustomFeedPrefs.urlsCache = CustomFeedPrefs.urls
            GeneralPrefs.playlistCache = false
            GeneralPrefs.shuffleVideos = false
            GeneralPrefs.alwaysProvideAudioTrack = false
            GeneralPrefs.loopUntilSkipped = false
            GeneralPrefs.loopShortVideos = false
            GeneralPrefs.maxVideoLength = maxSeconds
            GeneralPrefs.limitLongerVideos = LimitLongerVideos.LIMIT
            GeneralPrefs.mediaFadeInDuration = "100"
            GeneralPrefs.mediaFadeOutDuration = "100"
            val failuresBefore = PlaybackMetrics.process.totals.failures
            ActivityScenario.launch(TestActivity::class.java).use { scenario ->
                val initial =
                    ScreenControllerProbe.waitFor(scenario, description = "live HLS rendered") {
                        it.uri.endsWith("/a-live.m3u8") && it.isRenderingVideo && it.canSkip && it.currentPositionMs > 10_000
                    }
                var samplePosition = initial.currentPositionMs
                ScreenControllerProbe.waitFor(scenario, description = "real live HLS playback advances") {
                    // A window reload can move the relative position backwards.
                    samplePosition = minOf(samplePosition, it.currentPositionMs)
                    it.uri == initial.uri && it.isRenderingVideo && it.currentPositionMs >= samplePosition + 200
                }
                val controller = ScreenControllerProbe.controller(scenario)
                val finishes = AtomicInteger()
                scenario.onActivity {
                    val view = ScreenControllerProbe.getField<VideoPlayerView>(controller, "videoPlayer")
                    view.setOnPlayerListener(
                        object : VideoPlayerView.OnVideoPlayerEventListener by controller {
                            override fun onVideoAlmostFinished() {
                                finishes.incrementAndGet()
                                controller.onVideoAlmostFinished()
                            }
                        },
                    )
                }
                verify(scenario, controller, finishes)
                assertEquals("A stall/error must not substitute for the limit", failuresBefore, PlaybackMetrics.process.totals.failures)
                val reads = server.recordedRequests()
                assertTrue("Live window never refreshed", reads.count { it.path == "/a-live.m3u8" } >= 2)
                assertTrue("Only one segment read", reads.filter { it.path == "/clip.m4s" }.distinctBy { it.query }.size > 1)
            }
        } finally {
            YouTubeInstrumentationFixtures.resetAppState(context, db, prefs)
        }
    }

    @Test
    fun liveSkipLimitCountsActivePlaybackAndAdvancesExactlyOnceWithoutManualNext() {
        withLivePlaylist("10") { scenario, controller, finishes ->
            val start = SystemClock.uptimeMillis()
            SystemClock.sleep(5_000)
            scenario.onActivity { controller.togglePause() }
            val pausedAt = SystemClock.uptimeMillis()
            SystemClock.sleep(6_000) // The original wall-clock deadline passes while paused.
            val paused = ScreenControllerProbe.capture(scenario)
            assertTrue(paused.isPaused && !paused.isPlaying && paused.uri.endsWith("/a-live.m3u8"))
            assertEquals(0, finishes.get())

            scenario.onActivity { controller.togglePause() }
            val resumedAt = SystemClock.uptimeMillis()
            val next =
                ScreenControllerProbe.waitFor(scenario, timeoutMs = 9_000L, description = "automatic advance after live time cap") {
                    it.uri.endsWith("/control.mp4") && it.isRenderingVideo && it.currentPositionMs > 150
                }
            ScreenControllerProbe.waitFor(scenario, description = "finite successor keeps rendering and advancing") {
                it.uri == next.uri && it.isRenderingVideo && it.currentPositionMs >= next.currentPositionMs + 350
            }
            val activeWallMs = pausedAt - start + SystemClock.uptimeMillis() - resumedAt
            assertTrue("Playback limit consumed paused time: ${activeWallMs}ms", activeWallMs >= 8_000)
            assertEquals("Only one natural finish may advance this item", 1, finishes.get())
        }
    }

    @Test
    fun unlimitedProgressingLiveWindowNeverProducesAnAutomaticFinish() {
        withLivePlaylist("0") { scenario, _, finishes ->
            SystemClock.sleep(11_000)
            val live = ScreenControllerProbe.capture(scenario)
            assertTrue(live.uri.endsWith("/a-live.m3u8") && live.isRenderingVideo)
            assertEquals(0, finishes.get())
        }
    }

    @Test
    fun fiveSecondSlidingLiveWindowKeepsRenderingOnSamePlayerForSixtyActiveSeconds() {
        withLivePlaylist("0", ::registerFiveSecondWindows) { scenario, controller, finishes ->
            val viewed =
                object : Player.Listener {
                    var completedMs = 0L
                    var playingSince: Long? = null

                    fun activeMs(): Long = completedMs + (playingSince?.let { SystemClock.elapsedRealtime() - it } ?: 0L)

                    override fun onIsPlayingChanged(isPlaying: Boolean) {
                        completedMs = activeMs()
                        playingSince = if (isPlaying) SystemClock.elapsedRealtime() else null
                    }
                }

            fun currentPlayer() = ScreenControllerProbe.getField<VideoPlayerView>(controller, "videoPlayer").player as ExoPlayer

            lateinit var original: ExoPlayer
            val start = ScreenControllerProbe.capture(scenario)

            fun segments() = server.recordedRequests().filter { it.path == "/clip.m4s" && it.query.startsWith("sequence=") }

            fun newest(): Int = segments().maxOf { it.query.substringAfter('=').toInt() }
            val startSequence = newest()
            val samples = mutableListOf<String>()
            val window = Timeline.Window()

            fun windowStartMs() = original.currentTimeline.getWindow(original.currentMediaItemIndex, window).positionInFirstPeriodMs

            var initialWindowMs = 0L
            var windowMs = 0L
            var previousFrames = start.renderedFrames
            var lastSlot = 0
            var activeMs = 0L
            scenario.onActivity {
                original = currentPlayer()
                initialWindowMs = windowStartMs()
                viewed.onIsPlayingChanged(original.isPlaying)
                original.addListener(viewed)
            }
            try {
                val end =
                    ScreenControllerProbe.waitFor(
                        scenario,
                        timeoutMs = 90_000L,
                        pollIntervalMs = 500L,
                        description = "60 s of active sliding HLS",
                    ) { live ->
                        scenario.onActivity {
                            assertSame("Stall recovery silently replaced the player", original, currentPlayer())
                            assertTrue(original.isCurrentMediaItemLive && original.isCurrentMediaItemDynamic)
                            activeMs = viewed.activeMs()
                            windowMs = windowStartMs()
                        }
                        assertEquals("Screensaver switched items", start.uri, live.uri)
                        val slot = (activeMs / 15_000L).toInt()
                        if (slot > lastSlot) {
                            assertTrue("Decoder stopped producing frames", live.renderedFrames > previousFrames)
                            samples += "$activeMs:$windowMs:${live.currentPositionMs}:${live.renderedFrames}"
                            previousFrames = live.renderedFrames
                            lastSlot = slot
                        }
                        activeMs >= 60_000L && live.isRenderingVideo
                    }
                val finalSequence = newest()
                val windowAdvanceMs = windowMs - initialWindowMs
                assertTrue(
                    "Media3 window did not slide in 5 s increments: $windowAdvanceMs",
                    windowAdvanceMs >= 55_000L && windowAdvanceMs % 5_000L == 0L,
                )
                assertTrue("Window stopped publishing fresh segments", finalSequence - startSequence >= 11)
                assertTrue("Did not read distinct real byte ranges", segments().mapNotNull { it.rangeHeader }.distinct().size >= 12)
                assertTrue("Decoder did not sustain playback", end.renderedFrames - start.renderedFrames >= 120)
                assertEquals("Unexpected automatic finish", 0, finishes.get())
                assertTrue("Fallback MP4 was read", server.recordedRequests().none { it.path == "/control.mp4" })
                Log.i(
                    "LiveWindowProof",
                    "5s HLS sequence=$startSequence..$finalSequence active:window:relative:frames=$samples singlePlayer=true",
                )
            } finally {
                scenario.onActivity { original.removeListener(viewed) }
            }
        }
    }

    @Test
    fun oldAndDuplicateFinishCallbacksCannotAdvanceTheCurrentClip() {
        // This view is deliberately unattached: it queues its real finish Runnable. Drive that
        // specific callback at controlled times, including after replacement; Media3 itself
        // still loads the real source, renders, advances, and produces the genuine ENDED event.
        val finishes = AtomicInteger()
        val errors = AtomicInteger()
        lateinit var view: VideoPlayerView
        lateinit var viewPlayer: ExoPlayer
        var created = false

        fun queueClip(): Signals {
            val signals = Signals()
            instrumentation.runOnMainSync {
                viewPlayer.addListener(signals)
                view.setVideo(item("/control.mp4", AerialMediaSource.CUSTOM))
                view.start()
            }
            signals.requireFrame()
            return signals
        }
        val oldLoop = GeneralPrefs.loopUntilSkipped
        val oldMax = GeneralPrefs.maxVideoLength
        val oldRandom = GeneralPrefs.randomStartPosition
        try {
            instrumentation.runOnMainSync {
                GeneralPrefs.loopUntilSkipped = false
                GeneralPrefs.maxVideoLength = "0"
                GeneralPrefs.randomStartPosition = false
                view = VideoPlayerView(context)
                created = true
                view.setOnPlayerListener(
                    object : VideoPlayerView.OnVideoPlayerEventListener {
                        override fun onVideoAlmostFinished() {
                            finishes.incrementAndGet()
                        }

                        override fun onVideoError(isDecoderFailure: Boolean) {
                            errors.incrementAndGet()
                        }

                        override fun onVideoPrepared() = Unit

                        override fun onVideoPlaybackSpeedChanged() = Unit

                        override fun onVideoMetadataExtracted(metadata: ExtractedVideoMetadata) = Unit
                    },
                )
                viewPlayer = view.player as ExoPlayer
                viewPlayer.setVideoSurface(surface)
            }
            val first = queueClip()
            lateinit var previousFinish: Runnable
            instrumentation.runOnMainSync {
                previousFinish = ScreenControllerProbe.getField(view, "almostFinishedRunnable")
                viewPlayer.removeListener(first)
            }
            val second = queueClip()
            instrumentation.runOnMainSync {
                previousFinish.run()
                assertEquals("Callback crossed an item boundary", 0, finishes.get())
                val currentFinish = ScreenControllerProbe.getField<Runnable>(view, "almostFinishedRunnable")
                currentFinish.run()
                currentFinish.run()
                assertEquals("Expected exactly one fade signal", 1, finishes.get())
            }
            assertTrue(second.endedOrError.await(12, TimeUnit.SECONDS))
            second.error.get()?.let { throw AssertionError(it) }
            val error = PlaybackException("Controlled late load failure", null, PlaybackException.ERROR_CODE_IO_UNSPECIFIED)
            instrumentation.runOnMainSync {
                assertEquals("Real ENDED duplicated the fade signal", 1, finishes.get())
                view.onPlayerError(error)
                ScreenControllerProbe.getField<Runnable?>(view, "onErrorRunnable")?.run()
                assertEquals("Error following a finish must not start another transition", 0, errors.get())
            }
            queueClip()
            lateinit var queuedError: Runnable
            instrumentation.runOnMainSync {
                val timer = ScreenControllerProbe.getField<Runnable>(view, "almostFinishedRunnable")
                view.onPlayerError(error)
                queuedError = ScreenControllerProbe.getField(view, "onErrorRunnable")
                timer.run()
                queuedError.run()
                queuedError.run()
                assertEquals("Timer following a terminal error must not emit finish", 1, finishes.get())
                assertEquals("One terminal error for the item", 1, errors.get())
            }
            queueClip()
            instrumentation.runOnMainSync {
                queuedError.run()
                assertEquals("A retired error must not affect the new item", 1, errors.get())
            }
        } finally {
            instrumentation.runOnMainSync {
                if (created) view.release()
                GeneralPrefs.loopUntilSkipped = oldLoop
                GeneralPrefs.maxVideoLength = oldMax
                GeneralPrefs.randomStartPosition = oldRandom
            }
        }
    }

    @Test
    fun interruptedSegmentRequestCanRetryAndRender() {
        manifest(live = false)
        server.registerBehavior(
            "/clip.m4s",
            LocalRangeMediaServer.RouteBehavior.Sequence(
                listOf(LocalRangeMediaServer.RouteBehavior.HttpError(503, "Unavailable")),
                LocalRangeMediaServer.RouteBehavior.ServeFile(File(directory, "clip.m4s"), "video/mp4"),
            ),
        )
        play(item("/test.m3u8", AerialMediaSource.HLS)).requireFrame()
        assertTrue(server.recordedRequests().count { it.path == "/clip.m4s" } >= 2)
    }

    @Test
    fun missingPlaylistAndMissingSegmentAreErrorsAndPlayerCanRecover() {
        val badManifest = play(item("/unavailable.m3u8", AerialMediaSource.HLS))
        assertTrue(badManifest.endedOrError.await(20, TimeUnit.SECONDS))
        assertNotNull(badManifest.error.get())
        instrumentation.runOnMainSync { player.removeListener(badManifest) }
        manifest(live = false, segment = "absent.m4s")
        val missingSegment = play(item("/test.m3u8", AerialMediaSource.HLS))
        assertTrue(missingSegment.endedOrError.await(20, TimeUnit.SECONDS))
        assertNotNull(missingSegment.error.get())
        assertTrue(server.recordedRequests().any { it.path == "/absent.m4s" })
        instrumentation.runOnMainSync { player.removeListener(missingSegment) }
        manifest(live = false)
        play(item("/test.m3u8", AerialMediaSource.HLS)).requireFrame()
    }
}
