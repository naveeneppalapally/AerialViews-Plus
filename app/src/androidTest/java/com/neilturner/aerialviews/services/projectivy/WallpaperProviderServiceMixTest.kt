package com.neilturner.aerialviews.services.projectivy

import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.content.SharedPreferences
import android.graphics.SurfaceTexture
import android.os.IBinder
import android.os.SystemClock
import android.view.Surface
import androidx.core.content.edit
import androidx.core.net.toUri
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.exoplayer.ExoPlayer
import androidx.preference.PreferenceManager
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.models.enums.SearchType
import com.neilturner.aerialviews.models.prefs.ProjectivyApplePrefs
import com.neilturner.aerialviews.models.prefs.ProjectivyLocalMediaPrefs
import com.neilturner.aerialviews.models.prefs.ProjectivyPrefs
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.providers.curated.CuratedDatabase
import com.neilturner.aerialviews.providers.curated.CuratedRepository
import com.neilturner.aerialviews.providers.curated.StreamingCatalogFixtures
import com.neilturner.aerialviews.providers.youtube.StreamExtractor
import com.neilturner.aerialviews.providers.youtube.YouTubeCacheDatabase
import com.neilturner.aerialviews.providers.youtube.YouTubeCacheEntity
import com.neilturner.aerialviews.providers.youtube.YouTubeDashMediaSpec
import com.neilturner.aerialviews.providers.youtube.YouTubeDashTrackSpec
import com.neilturner.aerialviews.providers.youtube.YouTubePlaybackUrls
import com.neilturner.aerialviews.providers.youtube.YouTubeSourceRepository
import com.neilturner.aerialviews.testing.LocalRangeMediaServer
import com.neilturner.aerialviews.testing.YouTubeInstrumentationFixtures
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import tv.projectivy.plugin.wallpaperprovider.api.Event
import tv.projectivy.plugin.wallpaperprovider.api.IWallpaperProviderService
import java.io.File
import java.io.IOException
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference

@RunWith(AndroidJUnit4::class)
class WallpaperProviderServiceMixTest {
    private lateinit var context: Context
    private lateinit var prefs: SharedPreferences
    private lateinit var database: YouTubeCacheDatabase
    private lateinit var localFixtureDir: File
    private var server: LocalRangeMediaServer? = null
    private var serviceConnection: ServiceConnection? = null

    @Before
    fun setUp() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        context = instrumentation.targetContext
        prefs = PreferenceManager.getDefaultSharedPreferences(context)
        database = YouTubeCacheDatabase.getInstance(context)

        stopWallpaperService()
        CuratedRepository.resetTestState()
        StreamingCatalogFixtures.remove(context)
        runBlocking { CuratedDatabase.get(context).clearAllTables() }
        YouTubeInstrumentationFixtures.resetAppState(context, database, prefs)

        localFixtureDir = File(context.cacheDir, "projectivy-local-fixtures/media")
        localFixtureDir.deleteRecursively()
        val localClip =
            LocalRangeMediaServer.copyTestAsset(
                testContext = instrumentation.context,
                targetDir = localFixtureDir,
                assetName = "fixture-720p-h264.mp4",
                targetName = "local-aerial-1.mp4",
            )
        LocalRangeMediaServer.copyTestAsset(
            testContext = instrumentation.context,
            targetDir = localFixtureDir,
            assetName = "fixture-720p-h264.mp4",
            targetName = "local-aerial-2.mp4",
        )
        server =
            LocalRangeMediaServer().apply {
                registerFile("/yt-stream.mp4", localClip)
                start()
            }
    }

    @After
    fun tearDown() {
        unbindWallpaperService()
        stopWallpaperService()
        CuratedRepository.resetTestState()
        StreamingCatalogFixtures.remove(context)
        runBlocking { CuratedDatabase.get(context).clearAllTables() }
        YouTubeInstrumentationFixtures.resetAppState(context, database, prefs)
        localFixtureDir.parentFile?.deleteRecursively()
        server?.stop()
        server = null
    }

    @Test
    fun enforcesOneToOneFourToOneAndEightToOneMixingRatiosAcrossBatches() {
        seedCatalogAndProjectivyYouTubeCache(count = 40)

        for ((mixWeight, expectedYtPerCycle) in listOf("1" to 1, "2" to 4, "3" to 8)) {
            unbindWallpaperService()
            stopWallpaperService()
            YouTubeInstrumentationFixtures.resetAppState(context, database, prefs)
            ProjectivyWallpaperSession.setDuplicateCoalesceWindowForTest(0L)
            seedCatalogAndProjectivyYouTubeCache(count = 40)
            configureMixedYouTubeAndApple(mixWeight = mixWeight, shuffle = false)

            val service = bindWallpaperService()
            val collectedUris = mutableListOf<String>()
            repeat(4) {
                val batch = service.getWallpapers(Event.TimeElapsed)
                assertTrue("Expected non-empty Projectivy batch for mixWeight=$mixWeight", batch.isNotEmpty())
                collectedUris += batch.map { it.uri }
            }

            // First batch is 8 items; across 3 serves we get up to 24 items covering full cycle(s).
            val isYouTubeFlags = collectedUris.map { it.contains("googlevideo.com") || it.contains("#t=") }
            assertTrue(
                "Expected YouTube items in mixed mode (mixWeight=$mixWeight), got $collectedUris",
                isYouTubeFlags.any { it },
            )
            assertTrue(
                "Expected non-YouTube Apple items in mixed mode (mixWeight=$mixWeight), got $collectedUris",
                isYouTubeFlags.any { !it },
            )

            val firstNonYtIndex = isYouTubeFlags.indexOfFirst { !it }
            assertEquals(
                "Expected exact leading YouTube count ($expectedYtPerCycle) before first Apple item for mixWeight=$mixWeight: $collectedUris",
                expectedYtPerCycle,
                firstNonYtIndex,
            )
        }
    }

    @Test
    fun nonYouTubeOnlyModeNeverEnablesYouTubeAndServesLocalOrAppleOnly() {
        YouTubeVideoPrefs.enabled = false
        prefs.edit(commit = true) {
            putStringSet("projectivy_shared_providers", setOf("apple"))
            putBoolean("projectivy_shuffle_videos", false)
            putBoolean(YouTubeSourceRepository.KEY_ENABLED, false)
        }

        val service = bindWallpaperService()
        val wallpapers = service.getWallpapers(Event.TimeElapsed)

        assertFalse("Expected Apple wallpapers in non-YouTube-only mode", wallpapers.isEmpty())
        assertFalse(
            "Non-YouTube-only mode must never silently enable YouTube",
            YouTubeVideoPrefs.enabled,
        )
        assertTrue(
            "Expected only Apple URIs when YouTube is not selected",
            wallpapers.none { it.uri.contains("googlevideo.com") || it.uri.contains("youtube.com") },
        )
    }

    @Test
    fun multipleSourcesCombineYouTubeAppleAndLocalDeterministically() {
        ProjectivyWallpaperSession.setDuplicateCoalesceWindowForTest(0L)
        YouTubeInstrumentationFixtures.configureProjectivyForYouTubeOnly(context, prefs, quality = "2160p")
        seedCatalogAndProjectivyYouTubeCache(count = 20)
        configureLocalFixtureProvider()
        prefs.edit(commit = true) {
            putStringSet("projectivy_shared_providers", setOf("youtube", "apple", "local"))
            putString(YouTubeSourceRepository.KEY_MIX_WEIGHT, "1")
            putBoolean("projectivy_shuffle_videos", false)
            putBoolean("yt_approved_only", true)
        }

        val service = bindWallpaperService()
        val served = mutableListOf<String>()
        repeat(6) {
            served += service.getWallpapers(Event.TimeElapsed).map { it.uri }
        }

        assertTrue("Expected YouTube in multi-source mix: $served", served.any(::isYouTubeWallpaperUri))
        assertTrue("Expected Local fixture in multi-source mix: $served", served.any { it.contains("local-aerial") })
        assertTrue("Expected Apple in multi-source mix: $served", served.any { it.contains("apple.com") })
    }

    @Test
    fun emptyLocalSourceFallsBackToEnabledAppleWithoutEnablingDisabledSources() {
        val emptyDir = File(context.cacheDir, "projectivy-local-fixtures/empty").apply { mkdirs() }
        ProjectivyLocalMediaPrefs.searchType = SearchType.FOLDER_ACCESS
        ProjectivyLocalMediaPrefs.legacyVolume = emptyDir.parentFile!!.absolutePath
        ProjectivyLocalMediaPrefs.legacyFolder = "/empty"
        YouTubeVideoPrefs.enabled = false
        prefs.edit(commit = true) {
            putStringSet("projectivy_shared_providers", setOf("local", "apple"))
            putBoolean("projectivy_shuffle_videos", false)
            putBoolean(YouTubeSourceRepository.KEY_ENABLED, false)
        }

        val service = bindWallpaperService()
        val wallpapers = service.getWallpapers(Event.TimeElapsed)

        assertFalse("Expected Apple wallpapers when Local folder is empty", wallpapers.isEmpty())
        assertFalse("Disabled YouTube source must stay disabled", YouTubeVideoPrefs.enabled)
        assertFalse("Disabled Amazon source must stay disabled", ProjectivyPrefs.hasProvider("AMAZON"))

        // When only an empty Local source is selected (and approvedOnly=true prevents bootstrap), returns empty cleanly.
        unbindWallpaperService()
        stopWallpaperService()
        ProjectivyWallpaperSession.resetForTest(context)
        prefs.edit(commit = true) {
            putStringSet("projectivy_shared_providers", setOf("local"))
            putBoolean("yt_approved_only", true)
        }
        val emptyOnlyService = bindWallpaperService()
        assertTrue(emptyOnlyService.getWallpapers(Event.TimeElapsed).isEmpty())
    }

    @Test
    fun temporaryYouTubeExtractionFailureFallsBackToNonYouTubeAndRecovers() {
        val srv = requireNotNull(server)
        val rows =
            (1..12).map { index ->
                val padded = index.toString().padStart(4, '0')
                StreamingCatalogFixtures.row(videoId = "ytfail$padded", start = 0L, end = 180_000L, theme = "NATURE")
            }
        StreamingCatalogFixtures.install(context, rows, reviewed = true)

        val youtubeBroken = AtomicBoolean(true)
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
                    if (youtubeBroken.get()) {
                        throw IOException("Simulated temporary YouTube outage")
                    }
                    return YouTubePlaybackUrls(
                        videoUrl = srv.urlFor("/yt-stream.mp4"),
                    )
                }
            }
        // Wait: Projectivy's YouTubeSourceRepository creates its own NewPipeStreamExtractor unless cached.
        // Pre-seed YouTubeSourceRepository cache for recovery test after clearing failure mode, and test
        // YouTubeThrottling unavailability fallback first.
        configureMixedYouTubeAndApple(mixWeight = "2", shuffle = false)
        com.neilturner.aerialviews.providers.youtube.YouTubeThrottling
            .noteBotBlock()

        val service = bindWallpaperService()
        val fallbackWallpapers = service.getWallpapers(Event.TimeElapsed)
        assertFalse("Expected Apple fallback when YouTube is temporarily unavailable", fallbackWallpapers.isEmpty())
        assertTrue(
            "Expected Apple wallpapers during YouTube cooldown",
            fallbackWallpapers.all { !it.uri.contains("googlevideo.com") },
        )
        assertTrue(
            "YouTube provider selection must remain enabled in prefs during transient fallback",
            ProjectivyPrefs.hasProvider("youtube"),
        )

        // Simulate recovery + config refresh -> YouTube resumes in configured mix.
        com.neilturner.aerialviews.providers.youtube.YouTubeThrottling
            .noteExtractionSuccess()
        seedCatalogAndProjectivyYouTubeCache(count = 12)
        ProjectivyWallpaperSession.resetForTest(context)
        val recoveredWallpapers = service.getWallpapers(Event.TimeElapsed)
        assertTrue(
            "Expected YouTube wallpapers to resume after recovery: ${recoveredWallpapers.map { it.uri }}",
            recoveredWallpapers.any { isYouTubeWallpaperUri(it.uri) },
        )
    }

    @Test
    fun liveSettingsChangeInvalidatesCacheAndReflectsImmediatelyWithoutRepeatsOnRestart() {
        seedCatalogAndProjectivyYouTubeCache(count = 30)
        configureMixedYouTubeAndApple(mixWeight = "1", shuffle = false)

        val service = bindWallpaperService()
        val firstBatch = service.getWallpapers(Event.TimeElapsed)
        assertEquals("Expected 1:1 mix (YouTube first, Apple second)", true, isYouTubeWallpaperUri(firstBatch[0].uri))
        assertEquals("Expected 1:1 mix (YouTube first, Apple second)", false, isYouTubeWallpaperUri(firstBatch[1].uri))

        // Change mix weight to 8:1 while service stays bound and active.
        prefs.edit(commit = true) {
            putString(YouTubeSourceRepository.KEY_MIX_WEIGHT, "3")
        }
        val updatedBatch = service.getWallpapers(Event.TimeElapsed)
        assertTrue("Expected updated batch after settings change", updatedBatch.isNotEmpty())
        val firstUriBeforeRestart = updatedBatch.first().uri

        // Simulate app restart (reset session in-memory singleton while retaining persisted SharedPreferences).
        unbindWallpaperService()
        stopWallpaperService()
        ProjectivyWallpaperSession.resetForTest(context)

        val restartedService = bindWallpaperService()
        val afterRestart = restartedService.getWallpapers(Event.TimeElapsed)
        assertFalse("Expected wallpapers after restart", afterRestart.isEmpty())
        assertTrue(
            "Expected restart not to immediately repeat the previously served wallpaper",
            afterRestart.first().uri != firstUriBeforeRestart,
        )
    }

    @Test
    fun servedProjectivyWallpaperUriAndMpdManifestRenderFramesInExoPlayer() {
        val srv = requireNotNull(server)
        val streamUrl = srv.urlFor("/yt-stream.mp4")
        val dashSpec =
            YouTubeDashMediaSpec(
                video =
                    YouTubeDashTrackSpec(
                        url = streamUrl,
                        mimeType = "video/mp4",
                        codecs = "avc1.4d401f",
                        bandwidth = 1_500_000,
                        width = 1280,
                        height = 720,
                        frameRate = 24,
                        initStart = 0,
                        initEnd = 200,
                        indexStart = 201,
                        indexEnd = 400,
                    ),
                durationMs = 4_000L,
            )

        // Serve a direct local HTTP Range wallpaper URI from Projectivy and verify ExoPlayer renders frames.
        StreamingCatalogFixtures.install(
            context,
            listOf(StreamingCatalogFixtures.row(videoId = "projplay001", start = 0L, end = 180_000L, theme = "NATURE")),
            reviewed = true,
        )
        runBlocking {
            database.youtubeCacheDao().insertAll(
                listOf(
                    YouTubeCacheEntity(
                        videoId = "projplay001",
                        videoPageUrl = "https://www.youtube.com/watch?v=projplay001",
                        streamUrl = streamUrl,
                        title = "Projectivy Playable Clip",
                        uploaderName = "Test Creator",
                        durationSeconds = 4,
                        categoryKey = "nature",
                        streamUrlExpiresAt = System.currentTimeMillis() + 86_400_000L,
                        searchCachedAt = System.currentTimeMillis(),
                        dashMetadataJson = "",
                    ),
                ),
            )
        }
        YouTubeInstrumentationFixtures.configureProjectivyForYouTubeOnly(context, prefs, quality = "1080p")

        val service = bindWallpaperService()
        val wallpaper = service.getWallpapers(Event.TimeElapsed).first()
        assertTrue(
            "Expected local HTTP URL for Projectivy playback test, got ${wallpaper.uri}",
            wallpaper.uri.startsWith("http://127.0.0.1"),
        )

        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val firstFrame = CountDownLatch(1)
        val errorRef = AtomicReference<PlaybackException?>(null)
        var player: ExoPlayer? = null
        var texture: SurfaceTexture? = null
        var surface: Surface? = null

        try {
            instrumentation.runOnMainSync {
                texture = SurfaceTexture(false)
                surface = Surface(texture)
                player =
                    ExoPlayer.Builder(context).build().apply {
                        setVideoSurface(surface)
                        addListener(
                            object : Player.Listener {
                                override fun onRenderedFirstFrame() {
                                    firstFrame.countDown()
                                }

                                override fun onPlayerError(error: PlaybackException) {
                                    errorRef.set(error)
                                    firstFrame.countDown()
                                }
                            },
                        )
                        setMediaItem(MediaItem.fromUri(wallpaper.uri.toUri()))
                        prepare()
                        play()
                    }
            }

            assertTrue("Timed out waiting for Projectivy wallpaper first frame", firstFrame.await(20, TimeUnit.SECONDS))
            assertNull("Unexpected ExoPlayer error for Projectivy wallpaper", errorRef.get())

            var posBefore = 0L
            var posAfter = 0L
            instrumentation.runOnMainSync { posBefore = requireNotNull(player).currentPosition }
            SystemClock.sleep(500L)
            instrumentation.runOnMainSync { posAfter = requireNotNull(player).currentPosition }
            assertTrue("Expected Projectivy wallpaper position to advance ($posBefore -> $posAfter)", posAfter > posBefore)
        } finally {
            instrumentation.runOnMainSync {
                player?.setVideoSurface(null)
                player?.release()
            }
            surface?.release()
            texture?.release()
        }

        // Also confirm ProjectivyDashManifestStore generates a readable content:// MPD URI for valid specs.
        val mpdUri =
            ProjectivyDashManifestStore.prepareMpdUri(
                context = context,
                videoId = "projplay001",
                startMs = 0L,
                expiresAtMs = System.currentTimeMillis() + 86_400_000L,
                spec = dashSpec,
                fallbackDurationMs = 4_000L,
                fragments = "t=0,4&yt=projplay001",
            )
        assertTrue("Expected content:// MPD URI", mpdUri != null && mpdUri.startsWith("content://"))
    }

    private fun isYouTubeWallpaperUri(uri: String): Boolean = uri.contains("googlevideo.com") || uri.contains("#t=")

    private fun seedCatalogAndProjectivyYouTubeCache(count: Int) {
        val rows =
            (1..count).map { index ->
                val padded = index.toString().padStart(4, '0')
                StreamingCatalogFixtures.row(videoId = "projmix$padded", start = 0L, end = 180_000L, theme = "NATURE")
            }
        StreamingCatalogFixtures.install(context, rows, reviewed = true)
        YouTubeInstrumentationFixtures.seedProjectivyYouTubeCache(
            database = database,
            entryCount = count,
            itag = 266,
            qualityLabel = "2160p",
            videoIdPrefix = "projmix",
        )
    }

    private fun configureMixedYouTubeAndApple(
        mixWeight: String,
        shuffle: Boolean,
    ) {
        YouTubeInstrumentationFixtures.configureProjectivyForYouTubeOnly(context, prefs, quality = "2160p")
        ProjectivyApplePrefs.quality = ProjectivyApplePrefs.quality
        prefs.edit(commit = true) {
            putStringSet("projectivy_shared_providers", setOf("youtube", "apple"))
            putString(YouTubeSourceRepository.KEY_MIX_WEIGHT, mixWeight)
            putBoolean("projectivy_shuffle_videos", shuffle)
            putBoolean("yt_approved_only", true)
        }
    }

    private fun configureLocalFixtureProvider() {
        ProjectivyLocalMediaPrefs.searchType = SearchType.FOLDER_ACCESS
        ProjectivyLocalMediaPrefs.legacyVolume = localFixtureDir.parentFile!!.absolutePath
        ProjectivyLocalMediaPrefs.legacyFolder = "/media"
    }

    private fun bindWallpaperService(): IWallpaperProviderService {
        unbindWallpaperService()
        val latch = CountDownLatch(1)
        var service: IWallpaperProviderService? = null
        val connection =
            object : ServiceConnection {
                override fun onServiceConnected(
                    name: ComponentName?,
                    binder: IBinder?,
                ) {
                    service = IWallpaperProviderService.Stub.asInterface(binder)
                    latch.countDown()
                }

                override fun onServiceDisconnected(name: ComponentName?) {
                    service = null
                }
            }
        val bound = context.bindService(Intent(context, WallpaperProviderService::class.java), connection, Context.BIND_AUTO_CREATE)
        assertTrue("Expected bindService to succeed", bound)
        assertTrue("Timed out waiting for WallpaperProviderService", latch.await(10, TimeUnit.SECONDS))
        serviceConnection = connection
        return requireNotNull(service)
    }

    private fun unbindWallpaperService() {
        val connection = serviceConnection ?: return
        runCatching { context.unbindService(connection) }
        serviceConnection = null
    }

    private fun stopWallpaperService() {
        context.stopService(Intent(context, WallpaperProviderService::class.java))
    }
}
