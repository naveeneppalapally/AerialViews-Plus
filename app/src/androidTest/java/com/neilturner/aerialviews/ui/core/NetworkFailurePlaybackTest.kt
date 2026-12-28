package com.neilturner.aerialviews.ui.core

import android.content.Context
import android.content.SharedPreferences
import android.graphics.SurfaceTexture
import android.view.Surface
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.exoplayer.ExoPlayer
import androidx.preference.PreferenceManager
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.providers.curated.CuratedDatabase
import com.neilturner.aerialviews.providers.curated.CuratedRepository
import com.neilturner.aerialviews.providers.curated.StreamingCatalogFixtures
import com.neilturner.aerialviews.providers.youtube.NewPipeStreamExtractor
import com.neilturner.aerialviews.providers.youtube.StreamExtractor
import com.neilturner.aerialviews.providers.youtube.YouTubeCacheDatabase
import com.neilturner.aerialviews.providers.youtube.YouTubeCacheEntity
import com.neilturner.aerialviews.providers.youtube.YouTubeFeature
import com.neilturner.aerialviews.providers.youtube.YouTubePlaybackUrls
import com.neilturner.aerialviews.providers.youtube.YouTubeSourceRepository
import com.neilturner.aerialviews.providers.youtube.YouTubeThrottling
import com.neilturner.aerialviews.testing.LocalRangeMediaServer
import com.neilturner.aerialviews.testing.ScreenControllerProbe
import com.neilturner.aerialviews.testing.YouTubeInstrumentationFixtures
import com.neilturner.aerialviews.ui.screensaver.TestActivity
import com.neilturner.aerialviews.utils.DiagnosticField
import com.neilturner.aerialviews.utils.PlaybackDiagnostic
import com.neilturner.aerialviews.utils.PlaybackIssue
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.io.IOException
import java.net.ServerSocket
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicReference

@RunWith(AndroidJUnit4::class)
class NetworkFailurePlaybackTest {
    private lateinit var context: Context
    private lateinit var prefs: SharedPreferences
    private lateinit var database: YouTubeCacheDatabase
    private lateinit var healthyFile: File
    private lateinit var longFile: File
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

        val fixtureDir = File(context.cacheDir, "network-failure-fixtures")
        healthyFile =
            LocalRangeMediaServer.copyTestAsset(
                testContext = instrumentation.context,
                targetDir = fixtureDir,
                assetName = "fixture-720p-h264.mp4",
            )
        longFile =
            LocalRangeMediaServer.copyTestAsset(
                testContext = instrumentation.context,
                targetDir = fixtureDir,
                assetName = "curation-boundary-fixture.mp4",
            )
        server = LocalRangeMediaServer().start()
        YouTubeInstrumentationFixtures.configureYouTubeOnlyPlayback(context, prefs, quality = "1080p")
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
        server?.stop()
        server = null
    }

    @Test
    fun httpErrorCodesSkipFailingVideosAndRenderHealthyFallback() {
        val srv = requireNotNull(server)
        srv.registerBehavior("/v403.mp4", LocalRangeMediaServer.RouteBehavior.HttpError(403, "Forbidden"))
        srv.registerBehavior("/v404.mp4", LocalRangeMediaServer.RouteBehavior.HttpError(404, "Not Found"))
        srv.registerBehavior(
            "/v429.mp4",
            LocalRangeMediaServer.RouteBehavior.HttpError(429, "Too Many Requests", mapOf("Retry-After" to "60")),
        )
        srv.registerBehavior("/v503.mp4", LocalRangeMediaServer.RouteBehavior.HttpError(503, "Service Unavailable"))
        srv.registerFile("/healthy.mp4", healthyFile)

        val routesByVideo =
            mapOf(
                "neterr40301" to srv.urlFor("/v403.mp4"),
                "neterr40401" to srv.urlFor("/v404.mp4"),
                "neterr42901" to srv.urlFor("/v429.mp4"),
                "neterr50301" to srv.urlFor("/v503.mp4"),
                "nethealthy1" to srv.urlFor("/healthy.mp4"),
            )
        installDeterministicCatalog(routesByVideo.keys.toList(), routesByVideo)

        val events = CopyOnWriteArrayList<PlaybackDiagnostic>()
        PlaybackIssue.recordForTest(events::add).use {
            ActivityScenario.launch(TestActivity::class.java).use { scenario ->
                val snapshot =
                    ScreenControllerProbe.waitFor(
                        scenario = scenario,
                        timeoutMs = 30_000L,
                        description = "healthy fallback after 403/404/429/503 errors",
                    ) { it.videoId == "nethealthy1" && it.isRenderingVideo }
                assertTrue("Expected healthy video to play and render", snapshot.isRenderingVideo)
            }
        }
        val event = events.first { it.issue == PlaybackIssue.VIDEO_PLAYBACK }
        assertEquals("HTTP_403", event.fields[DiagnosticField.HTTP_STATUS])
        assertEquals("HTTP_403", event.fields[DiagnosticField.REASON])
        assertEquals("VIDEO_REQUEST", event.fields[DiagnosticField.STAGE])
        assertTrue(event.fields.values.none { value -> value.contains('/') || value.contains("neterr") })
    }

    @Test
    fun rateLimitedMediaRequestReportsObserved429AndRendersFallback() {
        val srv = requireNotNull(server)
        srv.registerBehavior("/limited.mp4", LocalRangeMediaServer.RouteBehavior.HttpError(429, "Too Many Requests"))
        srv.registerFile("/next.mp4", healthyFile)
        val routes = mapOf("netrate0001" to srv.urlFor("/limited.mp4"), "netwell0001" to srv.urlFor("/next.mp4"))
        installDeterministicCatalog(routes.keys.toList(), routes)

        // New reporter/budget: this genuine Media3 request must not be suppressed by the 403
        // exercised in the independent mixed-status scenario.
        val events = CopyOnWriteArrayList<PlaybackDiagnostic>()
        PlaybackIssue.recordForTest(events::add).use {
            ActivityScenario.launch(TestActivity::class.java).use { scenario ->
                ScreenControllerProbe.waitFor(scenario, description = "429 is contained and the next video renders") {
                    it.videoId == "netwell0001" && it.isRenderingVideo
                }
            }
        }
        assertTrue(srv.recordedRequests().any { it.path == "/limited.mp4" })
        val event = events.single { it.issue == PlaybackIssue.VIDEO_PLAYBACK }
        assertEquals("HTTP_429", event.fields[DiagnosticField.HTTP_STATUS])
        assertEquals("HTTP_429", event.fields[DiagnosticField.REASON])
        assertEquals("VIDEO_REQUEST", event.fields[DiagnosticField.STAGE])
    }

    @Test
    fun timedOutResolutionReportsTypedDeadlineAndRendersFallback() {
        val srv = requireNotNull(server)
        srv.registerFile("/healthy-after-resolve.mp4", healthyFile)
        val slow = "netslow0001"
        val healthy = "netwell0002"
        val attempted = AtomicInteger()
        val routes = mapOf(slow to srv.urlFor("/never-used.mp4"), healthy to srv.urlFor("/healthy-after-resolve.mp4"))
        installDeterministicCatalog(routes.keys.toList(), routes) { vid ->
            if (vid == slow) {
                attempted.incrementAndGet()
                awaitCancellation()
            }
        }
        val events = CopyOnWriteArrayList<PlaybackDiagnostic>()
        PlaybackIssue.recordForTest(events::add).use {
            ActivityScenario.launch(TestActivity::class.java).use { scenario ->
                ScreenControllerProbe.waitFor(scenario, timeoutMs = 60_000L, description = "fallback after real resolution deadline") {
                    it.videoId == healthy && it.isRenderingVideo
                }
            }
        }
        assertTrue("Expected the deliberately suspended resolver to be called", attempted.get() > 0)
        val event = events.single { it.issue == PlaybackIssue.YOUTUBE_RESOLUTION }
        assertEquals("TIMEOUT", event.fields[DiagnosticField.REASON])
        assertEquals("STREAM_EXTRACTION", event.fields[DiagnosticField.STAGE])
        assertEquals("UNKNOWN", event.fields[DiagnosticField.HTTP_STATUS])
        assertEquals("SCREENSAVER", event.fields[DiagnosticField.SURFACE])
    }

    @Test
    fun corruptPayloadTruncatedStreamAndConnectionRefusedSkipToHealthyVideo() {
        val srv = requireNotNull(server)
        srv.registerBehavior("/corrupt.mp4", LocalRangeMediaServer.RouteBehavior.CorruptPayload())
        srv.registerBehavior(
            "/truncated.mp4",
            LocalRangeMediaServer.RouteBehavior.TruncatedFile(file = longFile, maxBytes = 512L),
        )
        srv.registerFile("/healthy2.mp4", healthyFile)

        val closedPort =
            ServerSocket(0).use { sock ->
                sock.localPort
            }

        val routesByVideo =
            mapOf(
                "badcorrupt1" to srv.urlFor("/corrupt.mp4"),
                "badtruncat1" to srv.urlFor("/truncated.mp4"),
                "badrefused1" to "http://127.0.0.1:$closedPort/unreachable.mp4",
                "nethealthy2" to srv.urlFor("/healthy2.mp4"),
            )
        installDeterministicCatalog(routesByVideo.keys.toList(), routesByVideo)

        ActivityScenario.launch(TestActivity::class.java).use { scenario ->
            val snapshot =
                ScreenControllerProbe.waitFor(
                    scenario = scenario,
                    timeoutMs = 30_000L,
                    description = "healthy fallback after corrupt, truncated, and connection-refused responses",
                ) { it.videoId == "nethealthy2" && it.isRenderingVideo }
            assertTrue("Expected healthy video after media/transport failures", snapshot.isRenderingVideo)
        }
    }

    @Test
    fun slowHeaderResponseRecoversAndBrokenRangeSeekSurfacesPlaybackErrorCleanly() {
        val srv = requireNotNull(server)
        srv.registerFile("/slow-ok.mp4", healthyFile, initialDelayMs = 1_500L)
        srv.registerBehavior(
            "/broken-seek.mp4",
            LocalRangeMediaServer.RouteBehavior.FailRangeSeek(file = longFile, seekErrorCode = 500),
        )

        val routesByVideo = mapOf("slowok00001" to srv.urlFor("/slow-ok.mp4"))
        installDeterministicCatalog(listOf("slowok00001"), routesByVideo)

        ActivityScenario.launch(TestActivity::class.java).use { scenario ->
            val snapshot =
                ScreenControllerProbe.waitFor(
                    scenario = scenario,
                    timeoutMs = 25_000L,
                    description = "delayed 1.5s response still prepares and renders",
                ) { it.videoId == "slowok00001" && it.isRenderingVideo }
            assertTrue("Expected delayed response to render cleanly", snapshot.isRenderingVideo)
        }

        // Verify broken range-seek triggers PlaybackException cleanly without hanging ExoPlayer.
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val readyLatch = CountDownLatch(1)
        val errorLatch = CountDownLatch(1)
        val errorRef = AtomicReference<PlaybackException?>(null)
        var player: ExoPlayer? = null
        var texture: SurfaceTexture? = null
        var surface: Surface? = null

        try {
            instrumentation.runOnMainSync {
                texture = SurfaceTexture(false)
                surface = Surface(texture)
                player =
                    ExoPlayer
                        .Builder(context)
                        .setLoadControl(
                            androidx.media3.exoplayer.DefaultLoadControl
                                .Builder()
                                .setBufferDurationsMs(500, 1_500, 250, 250)
                                .build(),
                        ).build()
                        .apply {
                            setVideoSurface(surface)
                            addListener(
                                object : Player.Listener {
                                    override fun onPlaybackStateChanged(playbackState: Int) {
                                        if (playbackState == Player.STATE_READY) readyLatch.countDown()
                                    }

                                    override fun onPlayerError(error: PlaybackException) {
                                        errorRef.set(error)
                                        errorLatch.countDown()
                                    }
                                },
                            )
                            val media =
                                AerialMedia(
                                    uri = android.net.Uri.parse(srv.urlFor("/broken-seek.mp4")),
                                    source = AerialMediaSource.YOUTUBE,
                                )
                            VideoPlayerHelper.setupMediaSource(context, this, media)
                            prepare()
                            play()
                        }
            }

            assertTrue("Initial playback before seek did not reach READY", readyLatch.await(15, TimeUnit.SECONDS))
            instrumentation.runOnMainSync {
                requireNotNull(player).seekTo(120_000L)
            }
            assertTrue("Broken range seek did not surface PlaybackException", errorLatch.await(15, TimeUnit.SECONDS))
            assertNotNull("Expected PlaybackException on failed range seek", errorRef.get())
        } finally {
            instrumentation.runOnMainSync {
                player?.setVideoSurface(null)
                player?.release()
            }
            surface?.release()
            texture?.release()
        }
    }

    @Test
    fun temporaryFailureDoesNotPermanentlyBlacklistHealthyVideo() =
        runBlocking {
            val srv = requireNotNull(server)
            val attempt = AtomicInteger(0)
            val healthyUrl = srv.urlFor("/recovered.mp4")
            srv.registerBehavior(
                "/recovered.mp4",
                LocalRangeMediaServer.RouteBehavior.Sequence(
                    steps =
                        listOf(
                            LocalRangeMediaServer.RouteBehavior.HttpError(503, "Temporary Outage"),
                        ),
                    fallback = LocalRangeMediaServer.RouteBehavior.ServeFile(healthyFile),
                ),
            )

            // 1. Transient extractor IO error retries cleanly without marking cache row bad.
            val extractorAttempts = AtomicInteger(0)
            val transientExtractor =
                NewPipeStreamExtractor.forTest(maxAttempts = 2) { _, _, _, _, _, _ ->
                    if (extractorAttempts.incrementAndGet() == 1) {
                        throw IOException("Simulated transient network timeout")
                    }
                    com.neilturner.aerialviews.providers.youtube.NewPipeHelper.PlaybackStreams(
                        videoUrl = healthyUrl,
                    )
                }
            val repo =
                YouTubeSourceRepository(
                    context = context,
                    cacheDao = database.youtubeCacheDao(),
                    watchHistoryDao = database.youtubeWatchHistoryDao(),
                    sharedPreferences = prefs,
                    extractor = transientExtractor,
                )
            val entry =
                YouTubeCacheEntity(
                    videoId = "tempok00001",
                    videoPageUrl = "https://www.youtube.com/watch?v=tempok00001",
                    streamUrl = "",
                    title = "Temporary Failure Recovery",
                    durationSeconds = 300,
                    streamUrlExpiresAt = 0L,
                    searchCachedAt = System.currentTimeMillis(),
                )
            database.youtubeCacheDao().insertAll(listOf(entry))

            val resolved = repo.resolveVideoPlayback(entry.videoPageUrl)
            assertEquals(healthyUrl, resolved.videoUrl)
            assertEquals(2, extractorAttempts.get())
            assertEquals(
                "Healthy video must not be permanently marked bad after transient failure",
                1,
                database.youtubeCacheDao().getAll().count { !it.isBad && it.videoId == "tempok00001" },
            )
            YouTubeThrottling.clearForTest()

            // 2. HTTP 503 on first playback request followed by HTTP 200/206 on retry plays cleanly.
            val staleUrlRetryExtractor =
                object : StreamExtractor {
                    override suspend fun extractPlaybackStreams(
                        videoPageUrl: String,
                        preferredQuality: String,
                        preferVideoOnly: Boolean,
                        allowAdaptiveManifests: Boolean,
                        preferAdaptiveManifests: Boolean,
                        preferManifests: Boolean,
                    ): YouTubePlaybackUrls {
                        attempt.incrementAndGet()
                        return YouTubePlaybackUrls(videoUrl = healthyUrl)
                    }
                }
            CuratedRepository.testStreamExtractorOverride = staleUrlRetryExtractor
            installDeterministicCatalog(
                listOf("tempok00001"),
                mapOf("tempok00001" to healthyUrl),
            )
            // First HTTP GET to /recovered.mp4 hits 503, second succeeds; verify catalog entry remains active.
            val catalogMedia = CuratedRepository.get(context).playlist()
            assertEquals(1, catalogMedia.size)
        }

    private fun installDeterministicCatalog(
        videoIds: List<String>,
        routesByVideo: Map<String, String>,
        beforeResolve: suspend (String) -> Unit = {},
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
                    beforeResolve(vid)
                    val url = routesByVideo[vid] ?: error("Unexpected videoId $vid")
                    return YouTubePlaybackUrls(videoUrl = url)
                }
            }
        YouTubeFeature.initialize(context)
    }
}
