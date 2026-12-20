package com.neilturner.aerialviews.ui.screensaver

import android.content.Context
import android.content.SharedPreferences
import android.os.Debug
import android.os.SystemClock
import android.view.KeyEvent
import androidx.annotation.OptIn
import androidx.lifecycle.Lifecycle
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.analytics.AnalyticsListener
import androidx.media3.ui.PlayerView
import androidx.preference.PreferenceManager
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.filters.LargeTest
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
import com.neilturner.aerialviews.youtube.core.YouTubeRequestConfig
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import timber.log.Timber
import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * Extended deterministic soak test (60+ playback transitions and repeated lifecycle cycles).
 * Opt-in via `-Pandroid.testInstrumentationRunnerArguments.soakTest=true` for scheduled or
 * manual soak runs so normal PR checks remain fast.
 */
@LargeTest
@RunWith(AndroidJUnit4::class)
class PlaybackSoakTest {
    private lateinit var context: Context
    private lateinit var prefs: SharedPreferences
    private lateinit var database: YouTubeCacheDatabase
    private var localServer: LocalRangeMediaServer? = null

    @Before
    fun setUp() {
        assumeTrue(InstrumentationRegistry.getArguments().getString("soakTest") == "true")
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        context = instrumentation.targetContext
        prefs = PreferenceManager.getDefaultSharedPreferences(context)
        database = YouTubeCacheDatabase.getInstance(context)

        CuratedRepository.resetTestState()
        StreamingCatalogFixtures.remove(context)
        runBlocking { CuratedDatabase.get(context).clearAllTables() }
        YouTubeInstrumentationFixtures.resetAppState(context, database, prefs)

        val fixtureDir = File(context.cacheDir, "playback-soak-fixtures")
        val fixtureFile =
            LocalRangeMediaServer.copyTestAsset(
                testContext = instrumentation.context,
                targetDir = fixtureDir,
                assetName = "fixture-720p-h264.mp4",
            )
        val server =
            LocalRangeMediaServer().apply {
                registerFile("/soak.mp4", fixtureFile)
                start()
            }
        localServer = server

        YouTubeInstrumentationFixtures.configureYouTubeOnlyPlayback(context, prefs, quality = "1080p")
        YouTubeVideoPrefs.approvedOnly = true
        YouTubeVideoPrefs.playbackLengthMode = "segment"
        YouTubeVideoPrefs.playbackMaxMinutes = 8

        val rows =
            (1..80).map { index ->
                val padded = index.toString().padStart(4, '0')
                StreamingCatalogFixtures.row(
                    videoId = "soaktv_$padded",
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
                    val videoId = requireNotNull(YouTubeRequestConfig.extractVideoId(videoPageUrl)) { "Malformed soak fixture URL" }
                    return YouTubePlaybackUrls(
                        videoUrl = "${server.urlFor("/soak.mp4")}?vid=$videoId",
                    )
                }
            }
    }

    @After
    fun tearDown() {
        if (this::context.isInitialized) {
            CuratedRepository.resetTestState()
            StreamingCatalogFixtures.remove(context)
            runBlocking { CuratedDatabase.get(context).clearAllTables() }
            YouTubeInstrumentationFixtures.resetAppState(context, database, prefs)
        }
        localServer?.stop()
        localServer = null
    }

    private fun awaitProgress(
        scenario: ActivityScenario<TestActivity>,
        start: ScreenControllerProbe.Snapshot,
    ) = ScreenControllerProbe.waitFor(scenario, timeoutMs = 4_000L, description = "advancing decoded frames for ${start.videoId}") {
        it.videoId == start.videoId && it.isRenderingVideo && it.renderedFrames > start.renderedFrames &&
            it.currentPositionMs > start.currentPositionMs
    }

    @OptIn(UnstableApi::class)
    @Test
    fun sixtyTransitionsSoakMaintainsBoundedMemoryAndActivePlayback() {
        lateinit var view: PlayerView
        val decoderReleased = CountDownLatch(1)
        var releasedDecoderName = ""
        ActivityScenario.launch(TestActivity::class.java).use { scenario ->
            var current =
                ScreenControllerProbe.waitFor(
                    scenario = scenario,
                    timeoutMs = 25_000L,
                    description = "initial soak playback",
                ) { it.canSkip && it.isRenderingVideo && it.renderedFrames > 0 && it.videoId.isNotBlank() }
            current = awaitProgress(scenario, current)

            Runtime.getRuntime().gc()
            SystemClock.sleep(250L)
            val initialJavaKb = (Runtime.getRuntime().totalMemory() - Runtime.getRuntime().freeMemory()) / 1024L
            val initialNativeKb = Debug.getNativeHeapAllocatedSize() / 1024L

            val midRunSamplesKb = mutableListOf<Long>()
            var transitions = 0
            var resumes = 0
            repeat(60) { step ->
                val previousId = current.videoId
                scenario.onActivity { activity ->
                    activity.dispatchKeyEvent(KeyEvent(KeyEvent.ACTION_DOWN, KeyEvent.KEYCODE_DPAD_RIGHT))
                    activity.dispatchKeyEvent(KeyEvent(KeyEvent.ACTION_UP, KeyEvent.KEYCODE_DPAD_RIGHT))
                }
                current =
                    ScreenControllerProbe.waitFor(
                        scenario = scenario,
                        timeoutMs = 12_000L,
                        description = "soak transition $step from $previousId",
                    ) { it.canSkip && it.isRenderingVideo && it.renderedFrames > 0 && it.videoId.isNotBlank() && it.videoId != previousId }
                transitions++
                if (transitions == 20 || transitions == 40) {
                    scenario.moveToState(Lifecycle.State.STARTED)
                    scenario.moveToState(Lifecycle.State.RESUMED)
                    current = awaitProgress(scenario, current)
                    resumes++
                }
                if ((step + 1) % 20 == 0) {
                    Runtime.getRuntime().gc()
                    SystemClock.sleep(150L)
                    midRunSamplesKb += (Runtime.getRuntime().totalMemory() - Runtime.getRuntime().freeMemory()) / 1024L
                }
            }

            Runtime.getRuntime().gc()
            SystemClock.sleep(250L)
            val finalJavaKb = (Runtime.getRuntime().totalMemory() - Runtime.getRuntime().freeMemory()) / 1024L
            val finalNativeKb = Debug.getNativeHeapAllocatedSize() / 1024L

            val finalPlayback = awaitProgress(scenario, current)
            val requests = checkNotNull(localServer).recordedRequests()
            assertTrue("Expected real GETs to the loopback video fixture", requests.any { it.method == "GET" && it.path == "/soak.mp4" })
            Timber.i(
                "Soak: renderedTransitions=$transitions resumed=$resumes finalFrames=${finalPlayback.renderedFrames} positionMs=${finalPlayback.currentPositionMs} localRequests=${requests.size}",
            )
            Timber.i(
                "Soak telemetry: initialJava=${initialJavaKb}KB midSamples=${midRunSamplesKb}KB finalJava=${finalJavaKb}KB initialNative=${initialNativeKb}KB finalNative=${finalNativeKb}KB",
            )
            assertTrue("Soak Java heap delta exceeded bound", finalJavaKb - initialJavaKb < 128 * 1024L)
            assertTrue("Soak native heap delta exceeded bound", finalNativeKb - initialNativeKb < 128 * 1024L)
            val controller = ScreenControllerProbe.controller(scenario)
            scenario.onActivity {
                view = ScreenControllerProbe.getField(controller, "videoPlayer")
                val player = view.player as ExoPlayer
                // Renderer counters reset between items even when Media3 keeps using the same decoder.
                // Observe the actual release from the active player, not the last item's init count.
                player.addAnalyticsListener(
                    object : AnalyticsListener {
                        override fun onVideoDecoderReleased(
                            eventTime: AnalyticsListener.EventTime,
                            decoderName: String,
                        ) {
                            releasedDecoderName = decoderName
                            decoderReleased.countDown()
                        }
                    },
                )
            }
        }
        InstrumentationRegistry.getInstrumentation().runOnMainSync {
            assertNull("Soak player still attached after close", view.player)
        }
        assertTrue("No video decoder release callback after close", decoderReleased.await(3, TimeUnit.SECONDS))
        assertTrue("Missing released decoder identity", releasedDecoderName.isNotBlank())
        Timber.i("Soak teardown: detached player, released decoder=$releasedDecoderName")
    }
}
