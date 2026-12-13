package com.neilturner.aerialviews.ui.screensaver

import android.content.Context
import android.content.SharedPreferences
import android.os.SystemClock
import android.view.KeyEvent
import androidx.lifecycle.Lifecycle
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
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import timber.log.Timber
import java.io.File
import kotlin.math.roundToLong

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

            // Pause playback and confirm position freezes.
            scenario.onActivity {
                ScreenControllerProbe.controller(scenario).togglePause()
            }
            val paused =
                ScreenControllerProbe.waitFor(
                    scenario = scenario,
                    timeoutMs = 5_000L,
                    description = "paused state",
                ) { it.isPaused && !it.isPlaying }
            val pausedPos = paused.currentPositionMs
            SystemClock.sleep(800L)
            val pausedPosAfter = ScreenControllerProbe.capture(scenario).currentPositionMs
            assertTrue(
                "Expected playback position to remain paused (before=$pausedPos, after=$pausedPosAfter)",
                kotlin.math.abs(pausedPosAfter - pausedPos) < 250L,
            )

            // Resume playback and confirm natural completion transitions to the next video.
            scenario.onActivity {
                ScreenControllerProbe.controller(scenario).togglePause()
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
