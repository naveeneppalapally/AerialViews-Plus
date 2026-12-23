package com.neilturner.aerialviews.ui.core

import android.content.Context
import android.content.SharedPreferences
import android.view.KeyEvent
import androidx.core.content.edit
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.preference.PreferenceManager
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.models.prefs.CustomFeedPrefs
import com.neilturner.aerialviews.models.prefs.GeneralPrefs
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.providers.curated.CuratedDatabase
import com.neilturner.aerialviews.providers.curated.CuratedRepository
import com.neilturner.aerialviews.providers.curated.StreamingCatalogFixtures
import com.neilturner.aerialviews.providers.youtube.StreamExtractor
import com.neilturner.aerialviews.providers.youtube.YouTubeCacheDatabase
import com.neilturner.aerialviews.providers.youtube.YouTubeFeature
import com.neilturner.aerialviews.providers.youtube.YouTubePlaybackUrls
import com.neilturner.aerialviews.providers.youtube.YouTubeThrottling
import com.neilturner.aerialviews.testing.LocalRangeMediaServer
import com.neilturner.aerialviews.testing.ScreenControllerProbe
import com.neilturner.aerialviews.testing.YouTubeInstrumentationFixtures
import com.neilturner.aerialviews.ui.screensaver.TestActivity
import com.neilturner.aerialviews.utils.ConfirmedRecovery
import com.neilturner.aerialviews.utils.PlaybackMetrics
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotSame
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File

@RunWith(AndroidJUnit4::class)
class FailureRecoveryIntegrationTest {
    private lateinit var context: Context
    private lateinit var prefs: SharedPreferences
    private lateinit var database: YouTubeCacheDatabase
    private lateinit var fixtureDir: File
    private lateinit var healthyFile: File
    private var server: LocalRangeMediaServer? = null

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

        fixtureDir = File(context.cacheDir, "failure-recovery-fixtures")
        fixtureDir.deleteRecursively()
        healthyFile =
            LocalRangeMediaServer.copyTestAsset(
                testContext = instrumentation.context,
                targetDir = fixtureDir,
                assetName = "fixture-720p-h264.mp4",
            )
        server = LocalRangeMediaServer().start()
        YouTubeInstrumentationFixtures.configureYouTubeOnlyPlayback(context, prefs, quality = "1080p")
        GeneralPrefs.playlistCache = false
        YouTubeVideoPrefs.approvedOnly = true
        YouTubeVideoPrefs.playbackLengthMode = "segment"
        YouTubeVideoPrefs.playbackMaxMinutes = 8
        YouTubeVideoPrefs.shuffle = false
    }

    @After
    fun tearDown() {
        CuratedRepository.resetTestState()
        StreamingCatalogFixtures.remove(context)
        runBlocking { CuratedDatabase.get(context).clearAllTables() }
        YouTubeInstrumentationFixtures.resetAppState(context, database, prefs)
        fixtureDir.deleteRecursively()
        server?.stop()
        server = null
    }

    @Test
    fun stalledLoopbackSourceAdvancesWithoutAMedia3ErrorAndTheReplacementRenders() {
        val srv = requireNotNull(server)
        // This is a valid MP4. Bytes keep arriving faster than the socket read timeout, but
        // nowhere near fast enough to prepare the movie during the 60-second buffering grace.
        srv.registerBehavior(
            "/a-stall.mp4",
            LocalRangeMediaServer.RouteBehavior.ServeFile(healthyFile, perChunkDelayMs = 1_500, chunkBytes = 1),
        )
        // Long enough that a natural ENDED event cannot masquerade as, or interrupt, the recovery checks.
        val replacementFile =
            LocalRangeMediaServer.copyTestAsset(
                testContext = InstrumentationRegistry.getInstrumentation().context,
                targetDir = fixtureDir,
                assetName = "curation-boundary-fixture.mp4",
            )
        srv.registerFile("/b-play.mp4", replacementFile)
        val feed =
            File(fixtureDir, "stalled.csv").apply {
                writeText("${srv.urlFor("/a-stall.mp4")},A Stall\n${srv.urlFor("/b-play.mp4")},B Play\n")
            }
        srv.registerFile("/stalled.csv", feed)
        prefs.edit(commit = true) { putString("source_mode", "mixed") }
        YouTubeVideoPrefs.enabled = false
        GeneralPrefs.shuffleVideos = false
        GeneralPrefs.loopUntilSkipped = false
        GeneralPrefs.maxVideoLength = "0"
        CustomFeedPrefs.enabled = true
        CustomFeedPrefs.urls = srv.urlFor("/stalled.csv")
        CustomFeedPrefs.urlsCache = CustomFeedPrefs.urls
        val before = PlaybackMetrics.process.totals
        ActivityScenario.launch(TestActivity::class.java).use { scenario ->
            ScreenControllerProbe.waitFor(scenario, description = "stalled source actively buffering") {
                it.uri.endsWith("/a-stall.mp4") && it.playWhenReady && it.playbackState == Player.STATE_BUFFERING &&
                    srv.recordedRequests().any { request -> request.path == "/a-stall.mp4" }
            }
            val controller = ScreenControllerProbe.controller(scenario)
            lateinit var first: VideoPlayerView
            var transportError: PlaybackException? = null
            scenario.onActivity {
                first = ScreenControllerProbe.getField(controller, "videoPlayer")
                requireNotNull(first.player).addListener(
                    object : Player.Listener {
                        override fun onPlayerError(error: PlaybackException) {
                            transportError = error
                        }
                    },
                )
            }
            ScreenControllerProbe.waitFor(
                scenario,
                timeoutMs = 95_000,
                description = "stalled player replaced and healthy local frames advancing",
            ) {
                it.uri.endsWith("/b-play.mp4") && it.isRenderingVideo && it.currentPositionMs >= 300L
            }
            lateinit var replacement: VideoPlayerView
            scenario.onActivity {
                replacement = ScreenControllerProbe.getField(controller, "videoPlayer")
                assertNotSame(first, replacement)
                check(transportError == null) { "Recovered from a transport error instead of a stall: ${transportError?.errorCodeName}" }
                assertTrue(
                    "The stalled player must be released",
                    ScreenControllerProbe.getField<Boolean>(first, "isDestroyed") && first.player == null,
                )
                controller.togglePause()
            }
            val paused =
                ScreenControllerProbe.waitFor(scenario, description = "replacement paused") {
                    it.uri.endsWith("/b-play.mp4") && it.isPaused && !it.playWhenReady
                }
            scenario.onActivity { controller.togglePause() }
            ScreenControllerProbe.waitFor(scenario, description = "replacement resumes with confirmed frame and playhead progress") {
                it.uri.endsWith("/b-play.mp4") && it.isRenderingVideo && it.currentPositionMs >= paused.currentPositionMs + 500 &&
                    it.renderedFrames > paused.renderedFrames && PlaybackMetrics.process.totals.recoveries == before.recoveries + 1
            }
            scenario.onActivity {
                assertSame(replacement, ScreenControllerProbe.getField<VideoPlayerView>(controller, "videoPlayer"))
                val after = PlaybackMetrics.process.totals
                assertEquals("Only the stalled source should fail", before.failures + 1, after.failures)
                assertEquals("Only verified replacement progress should recover", before.recoveries + 1, after.recoveries)
                assertEquals(ConfirmedRecovery.RECREATED_PLAYER, after.lastRecovery)
            }
        }
    }

    @Test
    fun singleFailingVideoSuppressesAndAdvancesWithoutImmediateRepeat() {
        val srv = requireNotNull(server)
        srv.registerBehavior("/fail-video.mp4", LocalRangeMediaServer.RouteBehavior.HttpError(404, "Gone"))
        srv.registerFile("/healthy-video.mp4", healthyFile)

        installDeterministicCatalog(
            videoIds = listOf("failone0001", "healthy0002"),
            routesByVideo =
                mapOf(
                    "failone0001" to srv.urlFor("/fail-video.mp4"),
                    "healthy0002" to srv.urlFor("/healthy-video.mp4"),
                ),
        )

        val before = PlaybackMetrics.process.totals
        ActivityScenario.launch(TestActivity::class.java).use { scenario ->
            val healthyStart =
                ScreenControllerProbe.waitFor(
                    scenario = scenario,
                    timeoutMs = 25_000L,
                    description = "screensaver skips failing video and renders healthy0002",
                ) { it.videoId == "healthy0002" && it.isRenderingVideo }

            assertTrue("Expected failing video to enter temporary cooldown", YouTubeThrottling.isVideoSuppressed("failone0001"))
            assertFalse("Single failing video must not trip source-wide outage", YouTubeThrottling.isYouTubeUnavailable())

            val healthyAdvanced =
                ScreenControllerProbe.waitFor(
                    scenario = scenario,
                    timeoutMs = 15_000L,
                    description = "healthy video position advances after skipping failing video",
                ) { it.videoId == "healthy0002" && it.isRenderingVideo && it.currentPositionMs > healthyStart.currentPositionMs + 300L }
            assertTrue(
                "Expected advancing playback position on healthy video",
                healthyAdvanced.currentPositionMs > healthyStart.currentPositionMs,
            )
            // This four-second healthy clip can end before the regular watchdog sample. Its real
            // terminal render counter may establish proof, not simply prepare(), READY, or first frame.
            ScreenControllerProbe.waitFor(scenario, description = "exactly one confirmed recovery from the real 404") {
                PlaybackMetrics.process.totals.recoveries == before.recoveries + 1
            }
            val after = PlaybackMetrics.process.totals
            assertEquals(ConfirmedRecovery.RECREATED_PLAYER, after.lastRecovery)
            assertTrue("The 404 must reach playback diagnostics", after.failures > before.failures)
            assertEquals("One recovery after verified rendering and progress", before.recoveries + 1, after.recoveries)
            assertTrue("Count one startup across fallback", after.starts == before.starts + 1)
            assertTrue("Include the time spent on fallback", after.startupMs > before.startupMs)
        }
    }

    @Test
    fun shortFiniteClipFinishingDuringInitialFadeAdvancesToTheNextRealVideo() {
        val srv = requireNotNull(server)
        val tiny =
            LocalRangeMediaServer.copyTestAsset(
                InstrumentationRegistry.getInstrumentation().context,
                fixtureDir,
                "fixture-very-short.mp4",
            )
        srv.registerFile("/a-short.mp4", tiny)
        srv.registerFile("/b-next.mp4", healthyFile)
        val feed =
            File(fixtureDir, "short.csv").apply {
                writeText("${srv.urlFor("/a-short.mp4")},A Short\n${srv.urlFor("/b-next.mp4")},B Next\n")
            }
        srv.registerFile("/short.csv", feed)
        prefs.edit(commit = true) { putString("source_mode", "mixed") }
        YouTubeVideoPrefs.enabled = false
        GeneralPrefs.shuffleVideos = false
        GeneralPrefs.loopUntilSkipped = false
        GeneralPrefs.loopShortVideos = false
        GeneralPrefs.maxVideoLength = "0"
        GeneralPrefs.mediaFadeInDuration = "1500"
        CustomFeedPrefs.enabled = true
        CustomFeedPrefs.urls = srv.urlFor("/short.csv")
        CustomFeedPrefs.urlsCache = CustomFeedPrefs.urls
        ActivityScenario.launch(TestActivity::class.java).use { scenario ->
            ScreenControllerProbe.waitFor(scenario, description = "second local clip renders after short clip") {
                it.uri.endsWith("/b-next.mp4") && it.isRenderingVideo && it.currentPositionMs > 200 &&
                    srv.recordedRequests().any { request -> request.path == "/a-short.mp4" }
            }
        }
    }

    @Test
    fun mixedModeFallsBackToCustomSourceDuringOutageAndRestoresYouTubeOnRecovery() {
        val srv = requireNotNull(server)
        srv.registerFile("/fallback-a.mp4", healthyFile)
        srv.registerFile("/fallback-b.mp4", healthyFile)
        srv.registerFile("/recovered-yt.mp4", healthyFile)

        val csvFile =
            File(fixtureDir, "fallback-feed.csv").apply {
                parentFile?.mkdirs()
                writeText("${srv.urlFor("/fallback-a.mp4")},Fallback A\n${srv.urlFor("/fallback-b.mp4")},Fallback B\n")
            }
        val csvUrl = srv.urlFor("/fallback-feed.csv")
        srv.registerFile("/fallback-feed.csv", csvFile)

        prefs.edit(commit = true) {
            putString("source_mode", "mixed")
            putBoolean("playlist_cache", false)
            putBoolean("shuffle_videos", false)
        }
        CustomFeedPrefs.enabled = true
        CustomFeedPrefs.urls = csvUrl
        CustomFeedPrefs.urlsCache = csvUrl
        YouTubeVideoPrefs.enabled = true
        YouTubeVideoPrefs.mixWeight = "1"

        installDeterministicCatalog(
            videoIds = listOf("recyt000001", "recyt000002"),
            routesByVideo =
                mapOf(
                    "recyt000001" to srv.urlFor("/recovered-yt.mp4"),
                    "recyt000002" to srv.urlFor("/recovered-yt.mp4"),
                ),
        )

        var fakeNow = 20_000_000L
        YouTubeThrottling.setClockForTest { fakeNow }
        YouTubeThrottling.noteVideoExtractionFailure("outage00001", permanent = false)
        YouTubeThrottling.noteVideoExtractionFailure("outage00002", permanent = false)
        YouTubeThrottling.noteVideoExtractionFailure("outage00003", permanent = false)
        assertTrue("Expected incident cooldown after 3 extraction failures", YouTubeThrottling.isYouTubeUnavailable())

        ActivityScenario.launch(TestActivity::class.java).use { scenario ->
            val fallbackRender =
                ScreenControllerProbe.waitFor(
                    scenario = scenario,
                    timeoutMs = 25_000L,
                    description = "mixed mode renders fallback custom feed while YouTube is in cooldown",
                ) { it.isRenderingVideo && it.uri.contains("fallback-") }
            assertTrue("Expected fallback stream to render cleanly", fallbackRender.isRenderingVideo)
            assertTrue("YouTube preference must remain enabled during outage", YouTubeVideoPrefs.enabled)
            assertTrue("Custom feed preference must remain enabled", CustomFeedPrefs.enabled)

            // Expire cooldown and advance through the 2-item fallback window so background refresh restores YouTube.
            fakeNow += 20L * 60_000L
            assertFalse("Expected cooldown expiry after 20m", YouTubeThrottling.isYouTubeUnavailable())

            val deadline = System.currentTimeMillis() + 30_000L
            var restored = false
            while (System.currentTimeMillis() < deadline && !restored) {
                val snap = ScreenControllerProbe.capture(scenario)
                if (snap.isRenderingVideo && snap.videoId.startsWith("recyt")) {
                    restored = true
                    break
                }
                if (snap.canSkip) {
                    scenario.onActivity { activity ->
                        activity.dispatchKeyEvent(KeyEvent(KeyEvent.ACTION_DOWN, KeyEvent.KEYCODE_DPAD_RIGHT))
                        activity.dispatchKeyEvent(KeyEvent(KeyEvent.ACTION_UP, KeyEvent.KEYCODE_DPAD_RIGHT))
                    }
                }
                Thread.sleep(500L)
            }
            assertTrue("Expected mixed mode to restore YouTube playback automatically after cooldown recovery", restored)
        }
    }

    @Test
    fun youtubeOnlyOutageDisplaysBurnInSafeNoticeAndAutoRecoversWithoutUserAction() {
        val srv = requireNotNull(server)
        srv.registerFile("/recover-only.mp4", healthyFile)
        installDeterministicCatalog(
            videoIds = listOf("recover0001"),
            routesByVideo = mapOf("recover0001" to srv.urlFor("/recover-only.mp4")),
        )

        var fakeNow = 50_000_000L
        YouTubeThrottling.setClockForTest { fakeNow }
        YouTubeRecoveryPolicy.setRetryDelayOverrideForTest(500L)
        YouTubeThrottling.noteBotBlock()
        assertTrue(YouTubeFeature.isOnlyYouTubeSourceEnabled())

        ActivityScenario.launch(TestActivity::class.java).use { scenario ->
            val unavailable =
                ScreenControllerProbe.waitFor(
                    scenario = scenario,
                    timeoutMs = 20_000L,
                    description = "YouTube-only outage displays dimmed burn-in-safe notice instead of blank screen",
                ) {
                    !it.isRenderingVideo &&
                        it.loadingVisible &&
                        it.loadingText.contains("rate-limiting", ignoreCase = true) &&
                        it.loadingTextAlpha <= 0.75f
                }
            assertTrue("Expected dimmed unavailable notice text", unavailable.loadingTextAlpha <= 0.75f)
            assertTrue("Unrelated sources must stay disabled", YouTubeFeature.isOnlyYouTubeSourceEnabled())

            // Cooldown ends: recovery loop must resume playback automatically without key presses.
            fakeNow += 60L * 60_000L
            val recovered =
                ScreenControllerProbe.waitFor(
                    scenario = scenario,
                    timeoutMs = 25_000L,
                    description = "YouTube-only mode automatically resumes playback after cooldown expires",
                ) { it.isRenderingVideo && it.videoId == "recover0001" && it.loadingTextAlpha >= 0.99f }
            assertTrue("Expected recovered playback to render video frames", recovered.isRenderingVideo)
        }
    }

    private fun installDeterministicCatalog(
        videoIds: List<String>,
        routesByVideo: Map<String, String>,
    ) {
        val rows =
            videoIds.map { vid ->
                StreamingCatalogFixtures.row(
                    videoId = vid,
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
                    val vid = videoPageUrl.substringAfter("v=").substringBefore('&')
                    val url = routesByVideo[vid] ?: error("Unexpected videoId $vid")
                    return YouTubePlaybackUrls(videoUrl = url)
                }
            }
        YouTubeFeature.initialize(context)
    }
}
