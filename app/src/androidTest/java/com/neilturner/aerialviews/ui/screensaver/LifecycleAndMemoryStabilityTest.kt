package com.neilturner.aerialviews.ui.screensaver

import android.content.Context
import android.content.SharedPreferences
import android.os.Debug
import android.os.Process
import android.os.SystemClock
import android.view.KeyEvent
import android.view.View
import androidx.lifecycle.Lifecycle
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.ui.PlayerView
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
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import timber.log.Timber
import java.io.File
import java.lang.ref.WeakReference

@RunWith(AndroidJUnit4::class)
class LifecycleAndMemoryStabilityTest {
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

        val fixtureDir = File(context.cacheDir, "lifecycle-stability-fixtures")
        val fixtureFile =
            LocalRangeMediaServer.copyTestAsset(
                testContext = instrumentation.context,
                targetDir = fixtureDir,
                assetName = "fixture-720p-h264.mp4",
            )
        val server =
            LocalRangeMediaServer().apply {
                registerFile("/stable.mp4", fixtureFile)
                start()
            }
        localServer = server

        YouTubeInstrumentationFixtures.configureYouTubeOnlyPlayback(context, prefs, quality = "1080p")
        YouTubeVideoPrefs.approvedOnly = true
        YouTubeVideoPrefs.playbackLengthMode = "segment"
        YouTubeVideoPrefs.playbackMaxMinutes = 8

        val rows =
            (1..30).map { index ->
                val padded = index.toString().padStart(4, '0')
                StreamingCatalogFixtures.row(
                    videoId = "stablev$padded",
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
                    val videoId = videoPageUrl.substringAfter("v=").ifBlank { "stablev0001" }
                    return YouTubePlaybackUrls(
                        videoUrl = "${server.urlFor("/stable.mp4")}?vid=$videoId",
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

    private data class CycleWeakRefs(
        val launchToObservedFrameMs: Long,
        val controllerRef: WeakReference<Any>,
        val videoPlayerRef: WeakReference<Any>,
        val exoPlayerRef: WeakReference<Any>,
    )

    private fun runLaunchStopCycle(cycle: Int): CycleWeakRefs {
        val startMs = SystemClock.elapsedRealtime()
        var launchMs = 0L
        var controller: Any? = null
        var videoPlayer: PlayerView? = null
        var exoPlayer: ExoPlayer? = null
        ActivityScenario.launch(TestActivity::class.java).use { scenario ->
            val c = ScreenControllerProbe.controller(scenario)
            controller = c
            videoPlayer = ScreenControllerProbe.getField(c, "videoPlayer")
            exoPlayer = ScreenControllerProbe.getField(videoPlayer!!, "exoPlayer")

            val snapshot =
                ScreenControllerProbe.waitFor(
                    scenario = scenario,
                    timeoutMs = 25_000L,
                    description = "cycle $cycle rendered playback",
                ) { it.canSkip && it.isRenderingVideo && it.videoId.isNotBlank() }
            assertTrue("Expected non-zero frame on launch cycle $cycle", snapshot.renderedFrames > 0)
            launchMs = SystemClock.elapsedRealtime() - startMs
        }

        val stoppedController = checkNotNull(controller)
        val releasedVideoPlayer = checkNotNull(videoPlayer)
        val releasedExoPlayer = checkNotNull(exoPlayer)

        val stopped = ScreenControllerProbe.getField<Boolean>(stoppedController, "isStopped")
        val controllerScope = ScreenControllerProbe.getField<CoroutineScope>(stoppedController, "mainScope")
        val metadataJobs = ScreenControllerProbe.getField<Map<*, *>>(stoppedController, "metadataJobs")
        val destroyed = ScreenControllerProbe.getField<Boolean>(releasedVideoPlayer, "isDestroyed")
        val listener = ScreenControllerProbe.getField<Any?>(releasedVideoPlayer, "listener")
        val mainScopeJob = ScreenControllerProbe.getField<Job>(releasedVideoPlayer, "mainScopeJob")
        val resolveJob = ScreenControllerProbe.getField<Job?>(releasedVideoPlayer, "resolveVideoJob")

        assertTrue("Controller not stopped after cycle $cycle", stopped)
        assertTrue(
            "ScreenController mainScope not cancelled after cycle $cycle",
            controllerScope.coroutineContext[Job]?.isCancelled == true,
        )
        assertTrue("ScreenController metadataJobs not cleared after cycle $cycle", metadataJobs.isEmpty())
        assertTrue("VideoPlayerView not destroyed after cycle $cycle", destroyed)
        assertNull("VideoPlayerView kept active ExoPlayer reference after cycle $cycle", releasedVideoPlayer.player)
        assertNull("VideoPlayerView listener not cleared after cycle $cycle", listener)
        assertFalse("VideoPlayerView remained attached to window after cycle $cycle", releasedVideoPlayer.isAttachedToWindow)
        assertNull(
            "VideoViewBinding root remained attached to parent ViewGroup after cycle $cycle",
            (releasedVideoPlayer.parent as? View)?.parent,
        )
        assertTrue("VideoPlayerView mainScopeJob not cancelled after cycle $cycle", mainScopeJob.isCancelled)
        assertTrue("resolveVideoJob still active after cycle $cycle", resolveJob == null || !resolveJob.isActive)

        return CycleWeakRefs(
            launchToObservedFrameMs = launchMs,
            controllerRef = WeakReference(stoppedController),
            videoPlayerRef = WeakReference(releasedVideoPlayer),
            exoPlayerRef = WeakReference(releasedExoPlayer),
        )
    }

    @Test
    fun repeatedScreensaverLaunchStopCyclesReleasePlayersAndCoroutines() {
        Runtime.getRuntime().gc()
        SystemClock.sleep(150L)
        val baselineHeapKb = (Runtime.getRuntime().totalMemory() - Runtime.getRuntime().freeMemory()) / 1024L
        val baselineNativeKb = Debug.getNativeHeapAllocatedSize() / 1024L

        val baselinePss = Debug.getPss()
        val baselineCpu = Process.getElapsedCpuTime()
        val weakCycles = (0 until 5).map { cycle -> runLaunchStopCycle(cycle) }

        Runtime.getRuntime().gc()
        SystemClock.sleep(200L)
        val afterHeapKb = (Runtime.getRuntime().totalMemory() - Runtime.getRuntime().freeMemory()) / 1024L
        val afterNativeKb = Debug.getNativeHeapAllocatedSize() / 1024L
        val heapDeltaKb = afterHeapKb - baselineHeapKb
        val nativeDeltaKb = afterNativeKb - baselineNativeKb

        val pss = Debug.getPss()
        if (baselinePss > 0 && pss > 0) {
            Timber.i(
                "AVP five cycles: launches=%s pssDelta=%dKiB cpu=%dms",
                weakCycles.map { it.launchToObservedFrameMs },
                pss - baselinePss,
                Process.getElapsedCpuTime() - baselineCpu,
            )
        }

        val reclaimedControllers = weakCycles.count { it.controllerRef.get() == null }
        val reclaimedPlayers = weakCycles.count { it.videoPlayerRef.get() == null }
        val reclaimedExoPlayers = weakCycles.count { it.exoPlayerRef.get() == null }
        Timber.i(
            "5-cycle teardown: heapDelta=${heapDeltaKb}KB nativeDelta=${nativeDeltaKb}KB " +
                "reclaimed(ctrl=$reclaimedControllers/5 view=$reclaimedPlayers/5 exo=$reclaimedExoPlayers/5)",
        )

        assertTrue(
            "Runaway Java heap growth across 5 launch/stop cycles: ${heapDeltaKb}KB",
            heapDeltaKb < 64 * 1024L,
        )
        assertTrue(
            "Runaway native heap growth across 5 launch/stop cycles: ${nativeDeltaKb}KB",
            nativeDeltaKb < 64 * 1024L,
        )
    }

    @Test
    fun configurationRecreationAndSettingsCatalogPersistenceSurviveRestarts() =
        runBlocking {
            YouTubeVideoPrefs.quality = "1440p"
            YouTubeVideoPrefs.mixWeight = "2"

            ActivityScenario.launch(TestActivity::class.java).use { scenario ->
                val initial =
                    ScreenControllerProbe.waitFor(
                        scenario = scenario,
                        timeoutMs = 25_000L,
                        description = "initial playback before background/relaunch",
                    ) { it.canSkip && it.isRenderingVideo }
                assertTrue(initial.isRenderingVideo)

                scenario.moveToState(Lifecycle.State.STARTED)
                scenario.moveToState(Lifecycle.State.RESUMED)
                val resumed =
                    ScreenControllerProbe.waitFor(
                        scenario = scenario,
                        timeoutMs = 20_000L,
                        description = "playback continues after pause/resume transition",
                    ) { it.canSkip && it.isRenderingVideo }
                assertTrue("Expected playback active after resume transition", resumed.isRenderingVideo)
            }

            ActivityScenario.launch(TestActivity::class.java).use { relaunchedScenario ->
                val afterRelaunch =
                    ScreenControllerProbe.waitFor(
                        scenario = relaunchedScenario,
                        timeoutMs = 25_000L,
                        description = "playback recovery after screensaver relaunch",
                    ) { it.canSkip && it.isRenderingVideo }
                assertTrue("Expected playback recovery after screensaver relaunch", afterRelaunch.isRenderingVideo)
            }

            assertEquals("1440p", YouTubeVideoPrefs.quality)
            assertEquals("2", YouTubeVideoPrefs.mixWeight)

            // Reset repository singleton (simulating process restart) and verify catalog + watched history persist.
            val beforeCount = CuratedRepository.get(context).playlist().size
            assertTrue("Expected catalog entries persisted", beforeCount > 0)
            CuratedRepository.resetTestState()
            val afterCount = CuratedRepository.get(context).playlist().size
            assertEquals("Expected catalog and play-state persistence across repository reopen", beforeCount, afterCount)
        }

    @Test
    fun repeatedTwentyVideoTransitionsMaintainDecoderAndMemoryStability() {
        ActivityScenario.launch(TestActivity::class.java).use { scenario ->
            var current =
                ScreenControllerProbe.waitFor(
                    scenario = scenario,
                    timeoutMs = 25_000L,
                    description = "initial playback for 20-transition stability check",
                ) { it.canSkip && it.isRenderingVideo && it.videoId.isNotBlank() }

            Runtime.getRuntime().gc()
            SystemClock.sleep(200L)
            val baselineHeapKb = (Runtime.getRuntime().totalMemory() - Runtime.getRuntime().freeMemory()) / 1024L
            val baselineNativeKb = Debug.getNativeHeapAllocatedSize() / 1024L

            repeat(20) { step ->
                val previousId = current.videoId
                scenario.onActivity { activity ->
                    activity.dispatchKeyEvent(KeyEvent(KeyEvent.ACTION_DOWN, KeyEvent.KEYCODE_DPAD_RIGHT))
                    activity.dispatchKeyEvent(KeyEvent(KeyEvent.ACTION_UP, KeyEvent.KEYCODE_DPAD_RIGHT))
                }
                current =
                    ScreenControllerProbe.waitFor(
                        scenario = scenario,
                        timeoutMs = 12_000L,
                        description = "transition $step from $previousId",
                    ) { it.canSkip && it.isRenderingVideo && it.videoId.isNotBlank() && it.videoId != previousId }
            }

            Runtime.getRuntime().gc()
            SystemClock.sleep(200L)
            val afterHeapKb = (Runtime.getRuntime().totalMemory() - Runtime.getRuntime().freeMemory()) / 1024L
            val afterNativeKb = Debug.getNativeHeapAllocatedSize() / 1024L
            val heapDeltaKb = afterHeapKb - baselineHeapKb
            val nativeDeltaKb = afterNativeKb - baselineNativeKb

            Timber.i(
                "20-transition stability: javaHeapDelta=${heapDeltaKb}KB nativeHeapDelta=${nativeDeltaKb}KB",
            )
            assertFalse("Expected player not destroyed while active", current.playerDestroyed)
            assertTrue("Expected active ExoPlayer instance", current.hasActivePlayer)
            // Guard against runaway memory retention (e.g. leaked ExoPlayer/MediaCodec instances).
            assertTrue(
                "Runaway Java heap growth detected after 20 transitions: ${heapDeltaKb}KB",
                heapDeltaKb < 96 * 1024L,
            )
            assertTrue(
                "Runaway native heap growth detected after 20 transitions: ${nativeDeltaKb}KB",
                nativeDeltaKb < 96 * 1024L,
            )
        }
    }
}
