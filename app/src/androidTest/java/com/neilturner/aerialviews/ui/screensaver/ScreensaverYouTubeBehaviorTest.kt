package com.neilturner.aerialviews.ui.screensaver

import android.content.Context
import android.content.SharedPreferences
import android.os.SystemClock
import android.util.Log
import android.view.KeyEvent
import androidx.annotation.OptIn
import androidx.lifecycle.Lifecycle
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.PlayerMessage
import androidx.preference.PreferenceManager
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.providers.curated.CuratedDatabase
import com.neilturner.aerialviews.providers.curated.CuratedRepository
import com.neilturner.aerialviews.providers.curated.StreamingCatalogFixtures
import com.neilturner.aerialviews.providers.youtube.StreamExtractor
import com.neilturner.aerialviews.providers.youtube.YouTubeCacheDatabase
import com.neilturner.aerialviews.providers.youtube.YouTubePlaybackUrls
import com.neilturner.aerialviews.testing.LocalRangeMediaServer
import com.neilturner.aerialviews.testing.ScreenControllerProbe
import com.neilturner.aerialviews.testing.YouTubeInstrumentationFixtures
import com.neilturner.aerialviews.ui.core.VideoPlayerView
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import timber.log.Timber
import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.roundToLong

@OptIn(UnstableApi::class)
@RunWith(AndroidJUnit4::class)
class ScreensaverYouTubeBehaviorTest {
    private lateinit var context: Context
    private lateinit var prefs: SharedPreferences
    private lateinit var database: YouTubeCacheDatabase
    private var localServer: LocalRangeMediaServer? = null

    @Before
    fun setUp() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        context = instrumentation.targetContext
        prefs = PreferenceManager.getDefaultSharedPreferences(context)
        database = YouTubeCacheDatabase.getInstance(context)

        CuratedRepository.resetTestState()
        StreamingCatalogFixtures.remove(context)
        runBlocking { CuratedDatabase.get(context).clearAllTables() }
        YouTubeInstrumentationFixtures.resetAppState(context, database, prefs)

        val fixtureDir = File(context.cacheDir, "screensaver-smoke-fixtures")
        val fixtureFile =
            LocalRangeMediaServer.copyTestAsset(
                testContext = instrumentation.context,
                targetDir = fixtureDir,
                assetName = "curation-boundary-fixture.mp4",
            )
        val shortFixtureFile =
            LocalRangeMediaServer.copyTestAsset(
                testContext = instrumentation.context,
                targetDir = fixtureDir,
                assetName = "fixture-720p-h264.mp4",
            )
        val server =
            LocalRangeMediaServer().apply {
                registerFile("/fixture.mp4", fixtureFile)
                registerFile("/short-4s.mp4", shortFixtureFile)
                start()
            }
        localServer = server

        YouTubeInstrumentationFixtures.configureYouTubeOnlyPlayback(
            context = context,
            prefs = prefs,
            quality = "1080p",
        )
        YouTubeVideoPrefs.approvedOnly = true
        YouTubeVideoPrefs.playbackLengthMode = "segment"
        YouTubeVideoPrefs.playbackMaxMinutes = 8

        val rows =
            (1..24).map { index ->
                val padded = index.toString().padStart(4, '0')
                StreamingCatalogFixtures.row(
                    videoId = "smoketv$padded",
                    start = 0L,
                    end = 180_000L,
                    theme = "NATURE",
                )
            }
        StreamingCatalogFixtures.install(context, rows, reviewed = true)
        CuratedRepository.testStreamExtractorOverride =
            object : StreamExtractor {
                override suspend fun extractPlaybackStreams(
                    videoPageUrl: String,
                    preferredQuality: String,
                    preferVideoOnly: Boolean,
                    allowAdaptiveManifests: Boolean,
                    preferAdaptiveManifests: Boolean,
                    preferManifests: Boolean,
                ): YouTubePlaybackUrls {
                    val videoId = videoPageUrl.substringAfter("v=").ifBlank { "smoketv0001" }
                    return YouTubePlaybackUrls(
                        videoUrl = "${server.urlFor("/fixture.mp4")}?vid=$videoId",
                    )
                }
            }
    }

    @After
    fun tearDown() {
        CuratedRepository.resetTestState()
        StreamingCatalogFixtures.remove(context)
        runBlocking { CuratedDatabase.get(context).clearAllTables() }
        YouTubeInstrumentationFixtures.resetAppState(context, database, prefs)
        localServer?.stop()
        localServer = null
    }

    @Test
    fun dpadRightAdvancesToDifferentYouTubeVideoWithinReasonableTimeAndRendersFrames() {
        lateinit var controllerRef: Any
        lateinit var videoPlayerRef: Any
        ActivityScenario.launch(TestActivity::class.java).use { scenario ->
            val controller = ScreenControllerProbe.controller(scenario)
            controllerRef = controller
            videoPlayerRef = ScreenControllerProbe.getField(controller, "videoPlayer")

            val initialSnapshot =
                ScreenControllerProbe.waitFor(
                    scenario = scenario,
                    timeoutMs = 30_000L,
                    description = "initial rendered YouTube playback",
                ) { snapshot ->
                    snapshot.canSkip && snapshot.videoId.isNotBlank() && snapshot.isRenderingVideo
                }

            val posBefore = initialSnapshot.currentPositionMs
            SystemClock.sleep(1_200L)
            val afterPlay = ScreenControllerProbe.capture(scenario)
            assertTrue(
                "Expected initial playback position to advance (before=$posBefore, after=${afterPlay.currentPositionMs})",
                afterPlay.currentPositionMs > posBefore,
            )
            assertTrue("Expected non-zero video dimensions", afterPlay.videoWidth > 0 && afterPlay.videoHeight > 0)

            val latenciesMs = mutableListOf<Long>()
            val transitions = mutableListOf<String>()
            var previousVideoId = initialSnapshot.videoId

            repeat(10) {
                val startedAt = SystemClock.elapsedRealtime()
                dispatchKey(scenario, KeyEvent.KEYCODE_DPAD_RIGHT)
                val nextSnapshot =
                    ScreenControllerProbe.waitFor(
                        scenario = scenario,
                        timeoutMs = 12_000L,
                        description = "skip transition from $previousVideoId with rendered frame",
                    ) { snapshot ->
                        snapshot.canSkip &&
                            snapshot.videoId.isNotBlank() &&
                            snapshot.videoId != previousVideoId &&
                            snapshot.isRenderingVideo
                    }

                latenciesMs += SystemClock.elapsedRealtime() - startedAt
                transitions += "$previousVideoId -> ${nextSnapshot.videoId}"
                previousVideoId = nextSnapshot.videoId
            }

            // Confirm the final video continues advancing smoothly and does not remain stuck buffering.
            val finalPosBefore = ScreenControllerProbe.capture(scenario).currentPositionMs
            SystemClock.sleep(1_000L)
            val finalSnapshot = ScreenControllerProbe.capture(scenario)
            assertTrue(
                "Expected final video position to advance (before=$finalPosBefore, after=${finalSnapshot.currentPositionMs})",
                finalSnapshot.currentPositionMs > finalPosBefore,
            )

            val sortedLatencies = latenciesMs.sorted()
            val medianLatencyMs =
                if (sortedLatencies.isEmpty()) {
                    0L
                } else {
                    val middle = sortedLatencies.size / 2
                    if (sortedLatencies.size % 2 == 0) {
                        ((sortedLatencies[middle - 1] + sortedLatencies[middle]) / 2.0).roundToLong()
                    } else {
                        sortedLatencies[middle]
                    }
                }
            val maxLatencyMs = latenciesMs.maxOrNull() ?: 0L

            Timber.i(
                "Screensaver next-button timings ms=%s median=%s max=%s transitions=%s",
                latenciesMs,
                medianLatencyMs,
                maxLatencyMs,
                transitions,
            )

            assertTrue("Expected all skip transitions to stay under 8000ms, got $latenciesMs", maxLatencyMs < 8_000L)
            assertTrue("Expected median skip latency under 4000ms, got $medianLatencyMs ms", medianLatencyMs < 4_000L)
        }

        // Verify ScreenController.stop() and VideoPlayerView.release() executed cleanly on teardown.
        val stopped = ScreenControllerProbe.getField<Boolean>(controllerRef, "isStopped")
        val destroyed = ScreenControllerProbe.getField<Boolean>(videoPlayerRef, "isDestroyed")
        assertTrue("Expected ScreenController to be stopped after activity close", stopped)
        assertTrue("Expected VideoPlayerView to be destroyed after activity close", destroyed)
    }

    @Test
    fun pauseResumeAndNaturalClipEndTransitionVerifyRealPlayback() {
        val server = requireNotNull(localServer)
        CuratedRepository.testStreamExtractorOverride =
            object : StreamExtractor {
                override suspend fun extractPlaybackStreams(
                    videoPageUrl: String,
                    preferredQuality: String,
                    preferVideoOnly: Boolean,
                    allowAdaptiveManifests: Boolean,
                    preferAdaptiveManifests: Boolean,
                    preferManifests: Boolean,
                ): YouTubePlaybackUrls {
                    val videoId = videoPageUrl.substringAfter("v=").ifBlank { "smoketv0001" }
                    return YouTubePlaybackUrls(
                        videoUrl = "${server.urlFor("/short-4s.mp4")}?vid=$videoId",
                    )
                }
            }

        ActivityScenario.launch(TestActivity::class.java).use { scenario ->
            val playing =
                ScreenControllerProbe.waitFor(
                    scenario = scenario,
                    timeoutMs = 25_000L,
                    description = "playing short fixture",
                ) { snapshot ->
                    snapshot.canSkip && snapshot.isRenderingVideo && snapshot.videoId.isNotBlank()
                }
            val firstVideoId = playing.videoId

            val probe = PauseProbe(scenario, firstVideoId)
            val lastPausedPosition =
                try {
                    val ack = probe.pauseAndFence()
                    val samples = listOf(ack) + probe.observeWindow()
                    probe.assertPaused(samples)
                    samples.last().position
                } finally {
                    probe.close()
                }

            // Resume playback and confirm natural completion transitions to the next video.
            scenario.onActivity {
                ScreenControllerProbe.controller(scenario).togglePause()
            }
            ScreenControllerProbe.waitFor(scenario, timeoutMs = 5_000L, description = "same paused clip resumes and advances") {
                it.videoId == firstVideoId && !it.isPaused && it.playWhenReady && it.isRenderingVideo &&
                    it.currentPositionMs > lastPausedPosition
            }
            val transitioned =
                ScreenControllerProbe.waitFor(
                    scenario = scenario,
                    timeoutMs = 20_000L,
                    description = "natural end transition to next video",
                ) { snapshot ->
                    snapshot.videoId.isNotBlank() &&
                        snapshot.videoId != firstVideoId &&
                        snapshot.isRenderingVideo
                }
            assertFalse("Expected second video after transition", transitioned.videoId == firstVideoId)

            // Verify foreground lifecycle remains stable when moving STARTED -> RESUMED.
            scenario.moveToState(Lifecycle.State.RESUMED)
            SystemClock.sleep(500L)
            val afterLifecycle = ScreenControllerProbe.capture(scenario)
            assertFalse("Expected controller to remain active while resumed", afterLifecycle.isStopped)
        }
    }

    @Test
    fun pauseProbeRejectsPlaybackContinuingBehindPausedController() {
        ActivityScenario.launch(TestActivity::class.java).use { scenario ->
            val playing =
                ScreenControllerProbe.waitFor(scenario, description = "rendered control fixture") {
                    it.isRenderingVideo && it.videoId.isNotBlank()
                }
            val probe = PauseProbe(scenario, playing.videoId)
            val entered = CountDownLatch(1)
            val release = CountDownLatch(1)
            val gateTimedOut = AtomicBoolean(false)
            try {
                // Hold only the test player's playback thread. The UI can report paused
                // even while Media3 cannot yet have handled the command.
                scenario.onActivity {
                    probe.player
                        .createMessage { _, _ ->
                            entered.countDown()
                            gateTimedOut.set(!release.await(5, TimeUnit.SECONDS))
                        }.send()
                }
                assertTrue("Playback-thread control did not start", entered.await(5, TimeUnit.SECONDS))
                probe.pauseAndFence {
                    val early = probe.sample("before_gate_release")
                    assertTrue("Expected frontend pause before playback acknowledgment", early.paused && !early.playing && !early.pwr)
                    release.countDown()
                }
                assertFalse("Negative control gate expired before deliberate release", gateTimedOut.get())
                // Simulate a broken pause: the real renderer plays the SAME item
                // despite the controller remaining paused. No mocked positions.
                scenario.onActivity { probe.player.play() }
                ScreenControllerProbe.waitFor(scenario, description = "negative-control renderer playing") {
                    it.isPaused && it.isPlaying && it.isRenderingVideo
                }
                val samples = probe.observeWindow()
                assertTrue("Negative control must actually advance", probe.span(samples) >= 250L)
                val rejection = assertThrows(AssertionError::class.java) { probe.assertPaused(samples) }
                assertTrue(
                    "Expected the movement assertion, not an unrelated failure",
                    rejection.message.orEmpty().contains("paused position span"),
                )
            } finally {
                release.countDown()
                probe.close()
            }
        }
    }

    private data class Sample(
        val ms: Long,
        val position: Long,
        val paused: Boolean,
        val pwr: Boolean,
        val playing: Boolean,
        val state: Int,
        val frames: Int,
        val discontinuities: Int,
    )

    private class PauseProbe(
        private val scenario: ActivityScenario<TestActivity>,
        private val videoId: String,
    ) {
        private val controller = ScreenControllerProbe.controller(scenario)
        private val view = ScreenControllerProbe.getField<VideoPlayerView>(controller, "videoPlayer")
        lateinit var player: ExoPlayer
            private set
        private var discontinuities = 0
        private val listener =
            object : Player.Listener {
                override fun onPositionDiscontinuity(
                    oldPosition: Player.PositionInfo,
                    newPosition: Player.PositionInfo,
                    reason: Int,
                ) {
                    discontinuities++
                    Log.i("AVP-Pause", "PAUSE_PROBE discontinuity ms=${SystemClock.elapsedRealtime()} reason=$reason")
                }
            }

        init {
            scenario.onActivity {
                player = view.player as ExoPlayer
                player.addListener(listener)
            }
        }

        fun close() = scenario.onActivity { player.removeListener(listener) }

        fun sample(stage: String): Sample {
            lateinit var result: Sample
            scenario.onActivity {
                assertTrue(
                    "Controller or player replaced during pause",
                    ScreenControllerProbe.controller(scenario) === controller && view.player === player,
                )
                val s = ScreenControllerProbe.capture(scenario)
                assertTrue("Expected same active item during pause", s.hasActivePlayer && s.videoId == videoId && !s.isStopped)
                result =
                    Sample(
                        SystemClock.elapsedRealtime(),
                        s.currentPositionMs,
                        s.isPaused,
                        s.playWhenReady,
                        s.isPlaying,
                        s.playbackState,
                        s.renderedFrames,
                        discontinuities,
                    )
                Log.i("AVP-Pause", "PAUSE_PROBE $stage player=${System.identityHashCode(player)} $result")
            }
            return result
        }

        fun pauseAndFence(afterCommand: () -> Unit = {}): Sample {
            lateinit var marker: PlayerMessage
            lateinit var before: Sample
            lateinit var command: Sample
            scenario.onActivity {
                before = sample("before")
                assertTrue("Expected active playback before pause", before.playing && before.pwr && !before.paused)
                controller.togglePause()
                command = sample("command")
                // Media3 masks playWhenReady immediately. This untimed marker
                // travels through the same playback handler AFTER the pause.
                marker = player.createMessage { _, _ -> }.send()
            }
            afterCommand()
            assertTrue("Pause playback-thread marker not delivered", marker.blockUntilDelivered(5000L))
            val settled = sample("ack")
            Log.i("AVP-Pause", "PAUSE_PROBE fence latencyMs=${settled.ms - command.ms} deltaMs=${settled.position - command.position}")
            assertTrue("Pause not acknowledged in existing 5s deadline", settled.ms - before.ms < 5000L)
            assertTrue(
                "Player did not acknowledge pause on same timeline",
                settled.paused && !settled.pwr && !settled.playing && settled.state == Player.STATE_READY &&
                    settled.discontinuities == before.discontinuities,
            )
            return settled
        }

        fun observeWindow(): List<Sample> {
            val first = sample("start")
            return listOf(first) +
                listOf(400L, 800L).map { offset ->
                    SystemClock.sleep((first.ms + offset - SystemClock.elapsedRealtime()).coerceAtLeast(0L))
                    sample("hold$offset")
                }
        }

        fun span(samples: List<Sample>) = samples.maxOf { it.position } - samples.minOf { it.position }

        fun assertPaused(samples: List<Sample>) {
            assertTrue("Incomplete 800ms observation", samples.last().ms - samples.first().ms >= 800L)
            assertTrue("Expected paused position span <250ms: $samples", span(samples) < 250L)
            assertTrue(
                "Pause or timeline changed: $samples",
                samples.all {
                    it.paused && !it.pwr && !it.playing &&
                        it.state == Player.STATE_READY &&
                        it.discontinuities == samples.first().discontinuities
                },
            )
        }
    }

    private fun dispatchKey(
        scenario: ActivityScenario<TestActivity>,
        keyCode: Int,
    ) {
        scenario.onActivity { activity ->
            activity.dispatchKeyEvent(KeyEvent(KeyEvent.ACTION_DOWN, keyCode))
            activity.dispatchKeyEvent(KeyEvent(KeyEvent.ACTION_UP, keyCode))
        }
    }
}
