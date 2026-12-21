package com.neilturner.aerialviews.services.projectivy

import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.content.SharedPreferences
import android.graphics.SurfaceTexture
import android.net.Uri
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
import com.neilturner.aerialviews.providers.youtube.NewPipeHelper
import com.neilturner.aerialviews.providers.youtube.NewPipeStreamExtractor
import com.neilturner.aerialviews.providers.youtube.YouTubeCacheDatabase
import com.neilturner.aerialviews.providers.youtube.YouTubeDashMediaSpec
import com.neilturner.aerialviews.providers.youtube.YouTubeDashTrackSpec
import com.neilturner.aerialviews.providers.youtube.YouTubeFeature
import com.neilturner.aerialviews.providers.youtube.YouTubePlaybackUrls
import com.neilturner.aerialviews.providers.youtube.YouTubeSourceRepository
import com.neilturner.aerialviews.providers.youtube.YouTubeThrottling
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
import org.schabi.newpipe.extractor.MediaFormat
import org.schabi.newpipe.extractor.services.youtube.ItagItem
import org.schabi.newpipe.extractor.stream.AudioStream
import timber.log.Timber
import tv.projectivy.plugin.wallpaperprovider.api.Event
import tv.projectivy.plugin.wallpaperprovider.api.IWallpaperProviderService
import tv.projectivy.plugin.wallpaperprovider.api.Wallpaper
import java.io.File
import java.io.IOException
import java.util.Collections
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicLong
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
        val video1080p =
            LocalRangeMediaServer.copyTestAsset(
                testContext = instrumentation.context,
                targetDir = localFixtureDir.parentFile!!,
                assetName = "fixture-dash-video.mp4",
            )
        val aacAudio =
            LocalRangeMediaServer.copyTestAsset(
                testContext = instrumentation.context,
                targetDir = localFixtureDir.parentFile!!,
                assetName = "fixture-dash-audio.m4a",
            )
        server =
            LocalRangeMediaServer().apply {
                registerFile("/yt-stream.mp4", localClip)
                registerFile("/yt-video-1080p.mp4", video1080p)
                registerFile("/yt-audio-aac.m4a", aacAudio, contentType = "audio/mp4")
                registerFile("/yt-audio-opus.webm", aacAudio, contentType = "audio/webm")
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

            // Verify complete repeating 1:1, 4:1, and 8:1 source-mix cycles across batches.
            val isYouTubeFlags = collectedUris.map(::isYouTubeWallpaperUri)
            assertTrue(
                "Expected YouTube items in mixed mode (mixWeight=$mixWeight), got $collectedUris",
                isYouTubeFlags.any { it },
            )
            assertTrue(
                "Expected non-YouTube Apple items in mixed mode (mixWeight=$mixWeight), got $collectedUris",
                isYouTubeFlags.any { !it },
            )

            assertCompleteMixCycles(
                isYouTubeFlags = isYouTubeFlags,
                expectedYtPerCycle = expectedYtPerCycle,
                minCompleteCycles = 2,
                contextLabel = "enforcesOneToOneFourToOneAndEightToOneMixingRatiosAcrossBatches(mixWeight=$mixWeight)",
                uris = collectedUris,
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
            wallpapers.all { isAppleWallpaperUri(it.uri) },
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
        assertTrue("Expected Apple in multi-source mix: $served", served.any(::isAppleWallpaperUri))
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
        assertTrue("Fallback entries must be readable Apple movie URIs", wallpapers.all { isAppleWallpaperUri(it.uri) })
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
        ProjectivyWallpaperSession.setDuplicateCoalesceWindowForTest(0L)
        val rows =
            (1..24).map { index ->
                val padded = index.toString().padStart(4, '0')
                StreamingCatalogFixtures.row(videoId = "ytfail_$padded", start = 0L, end = 180_000L, theme = "NATURE")
            }
        StreamingCatalogFixtures.install(context, rows, reviewed = true)

        val fixtureIds = rows.map { it.getString("videoId") }.toSet()
        val fakeNowMs = AtomicLong(System.currentTimeMillis())
        YouTubeThrottling.setClockForTest { fakeNowMs.get() }

        val youtubeBroken = AtomicBoolean(true)
        val extractionAttempts = AtomicInteger(0)
        val calledUrls = Collections.synchronizedList(mutableListOf<String>())
        val aacSelectionVerified = AtomicBoolean(false)

        val videoFixtureUrl = srv.urlFor("/yt-video-1080p.mp4?itag=266&quality_label=2160p")
        val aacAudioUrl = srv.urlFor("/yt-audio-aac.m4a")
        val opusAudioUrl = srv.urlFor("/yt-audio-opus.webm")

        YouTubeFeature.testStreamExtractorOverride =
            NewPipeStreamExtractor.forTest(
                maxAttempts = 2,
                delayFn = {},
            ) { videoPageUrl, _, _, _, _, _ ->
                require(videoPageUrl.toUri().getQueryParameter("v").orEmpty() in fixtureIds) { "Unexpected catalog URL: $videoPageUrl" }
                extractionAttempts.incrementAndGet()
                calledUrls += videoPageUrl
                if (youtubeBroken.get()) {
                    throw IOException("Simulated temporary YouTube outage for $videoPageUrl")
                }

                // Prefer AAC (mp4a.40.2 @ 128kbps) over higher-bitrate Opus (160kbps) via real selector.
                val opusAudio =
                    buildTestAudioStream(
                        itag = 251,
                        codec = "opus",
                        bitrate = 160_000,
                        mediaFormat = MediaFormat.WEBMA,
                        url = opusAudioUrl,
                    )
                val aacAudio =
                    buildTestAudioStream(
                        itag = 140,
                        codec = "mp4a.40.2",
                        bitrate = 128_000,
                        mediaFormat = MediaFormat.M4A,
                        url = aacAudioUrl,
                    )
                val chosenAudio =
                    requireNotNull(NewPipeHelper.selectBestAudioStreamForTest(listOf(opusAudio, aacAudio))) {
                        "Expected NewPipeHelper audio selector to choose a stream"
                    }
                assertEquals("Expected AAC stream (itag 140) to be preferred over Opus", 140, chosenAudio.getItag())
                assertEquals(aacAudioUrl, chosenAudio.getContent())
                aacSelectionVerified.set(true)

                // The fragmented fixtures use the Initialization and sidx ranges from FFmpeg's single-file DASH output.
                NewPipeHelper.PlaybackStreams(
                    videoUrl = videoFixtureUrl,
                    audioUrl = chosenAudio.getContent(),
                    dashMediaSpec = dashFixtureSpec(videoFixtureUrl, chosenAudio.getContent()),
                )
            }

        configureMixedYouTubeAndApple(mixWeight = "2", shuffle = false)

        val service = bindWallpaperService()
        val fallbackWallpapers = service.getWallpapers(Event.TimeElapsed)

        assertTrue(
            "Expected injected Projectivy StreamExtractor to be called during resolution (attempts=${extractionAttempts.get()})",
            extractionAttempts.get() >= 6,
        )
        assertTrue(
            "Expected at least 3 distinct catalog videos attempted before incident trip: $calledUrls",
            calledUrls.distinct().size >= 3,
        )
        assertTrue(
            "Expected real retry/throttling policy to activate incident cooldown organically",
            YouTubeThrottling.isIncidentCooldownActive(),
        )
        assertFalse("Expected Apple fallback when YouTube is temporarily unavailable", fallbackWallpapers.isEmpty())
        assertTrue(
            "Expected Apple wallpapers during YouTube cooldown: ${fallbackWallpapers.map { it.uri }}",
            fallbackWallpapers.all { isAppleWallpaperUri(it.uri) },
        )
        assertTrue(
            "YouTube provider selection must remain enabled in prefs during transient fallback",
            ProjectivyPrefs.hasProvider("youtube"),
        )
        assertTrue("YouTube enabled pref must remain true during transient fallback", YouTubeVideoPrefs.enabled)

        // Advance controlled clock past the 15-minute incident & per-video cooldown without reseeding
        // session state or manually calling noteExtractionSuccess().
        srv.clearRequests()
        val attemptsAtFallback = extractionAttempts.get()
        youtubeBroken.set(false)
        fakeNowMs.addAndGet(16 * 60_000L)

        var recoveredWallpaper: Wallpaper? = null
        for (attempt in 1..6) {
            val batch = service.getWallpapers(Event.TimeElapsed)
            val ytCandidate = batch.firstOrNull { isYouTubeWallpaperUri(it.uri) }
            if (ytCandidate != null) {
                recoveredWallpaper = ytCandidate
                break
            }
            SystemClock.sleep(150L)
        }
        val activeYtWallpaper =
            requireNotNull(recoveredWallpaper) {
                "Expected Projectivy to organically recover YouTube playback after cooldown expiry without reseeding"
            }

        assertFalse(
            "Expected real retry/extraction path to clear incident cooldown on success",
            YouTubeThrottling.isIncidentCooldownActive(),
        )
        assertTrue(
            "Expected extractor attempts to increase on recovery ($attemptsAtFallback -> ${extractionAttempts.get()})",
            extractionAttempts.get() > attemptsAtFallback,
        )
        assertTrue("Expected AAC audio selection to be verified during recovery", aacSelectionVerified.get())
        assertTrue(
            "Expected recovered YouTube wallpaper to serve Projectivy MPD content URI, got ${activeYtWallpaper.uri}",
            Uri.parse(activeYtWallpaper.uri).authority == "${context.packageName}.projectivy.mpd",
        )

        val mpdXml =
            context.contentResolver.openInputStream(activeYtWallpaper.uri.toUri())?.use { input ->
                input.bufferedReader().readText()
            }
        assertTrue("Expected readable MPD manifest XML for recovered wallpaper", !mpdXml.isNullOrBlank())
        assertTrue("Expected MPD manifest to reference AAC fixture /yt-audio-aac.m4a", mpdXml!!.contains("/yt-audio-aac.m4a"))
        assertTrue("Expected MPD manifest to declare AAC codecs mp4a.40.2", mpdXml.contains("mp4a.40.2"))
        assertFalse("Expected MPD manifest not to select Opus audio", mpdXml.contains("/yt-audio-opus.webm"))

        // Play recovered Projectivy wallpaper through ExoPlayer and verify HTTP fixture requests.
        assertExoPlayerPlaysAndRequestsFixtures(
            wallpaperUri = activeYtWallpaper.uri,
            server = srv,
            expectedRequestPaths = listOf("/yt-video-1080p.mp4", "/yt-audio-aac.m4a"),
            forbiddenRequestPaths = listOf("/yt-audio-opus.webm"),
        )

        // Verify complete 1:1, 4:1, and 8:1 source mixing cycles continue cleanly post-recovery
        // without resetting the session or manually seeding caches.
        for ((mixWeight, expectedYtPerCycle) in listOf("1" to 1, "2" to 4, "3" to 8)) {
            prefs.edit(commit = true) {
                putString(YouTubeSourceRepository.KEY_MIX_WEIGHT, mixWeight)
            }
            val postRecoveryUris = collectMixedUrisAfterNonYouTubeAnchor(service, minItemsAfterAnchor = (expectedYtPerCycle + 1) * 2)
            assertCompleteMixCycles(
                isYouTubeFlags = postRecoveryUris.map(::isYouTubeWallpaperUri),
                expectedYtPerCycle = expectedYtPerCycle,
                minCompleteCycles = 2,
                contextLabel = "post-recovery mixWeight=$mixWeight",
                uris = postRecoveryUris,
            )
        }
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
        val directId = "projplay001"
        val dashId = "projdash001"
        val directPath = "/yt-stream.mp4"
        val videoPath = "/yt-video-1080p.mp4"
        val audioPath = "/yt-audio-aac.m4a"
        val streamUrl = srv.urlFor(directPath)
        val dashVideoUrl = srv.urlFor(videoPath)
        val dashAudioUrl = srv.urlFor(audioPath)

        // Cold cache: both URIs must be resolved by the actual service through the exact fixture
        // IDs, not a preseeded cache entry or a live extractor.
        StreamingCatalogFixtures.install(
            context,
            listOf(directId, dashId).map { StreamingCatalogFixtures.row(videoId = it, start = 0L, end = 180_000L, theme = "NATURE") },
            reviewed = true,
        )
        YouTubeInstrumentationFixtures.configureProjectivyForYouTubeOnly(context, prefs, quality = "1080p")
        val requestedIds =
            YouTubeInstrumentationFixtures.installProjectivyStreamFixtures(
                mapOf(
                    directId to YouTubePlaybackUrls(videoUrl = streamUrl),
                    dashId to
                        YouTubePlaybackUrls(
                            videoUrl = dashVideoUrl,
                            audioUrl = dashAudioUrl,
                            dashMediaSpec = dashFixtureSpec(dashVideoUrl, dashAudioUrl),
                        ),
                ),
            )

        ProjectivyWallpaperSession.setDuplicateCoalesceWindowForTest(0L)
        val service = bindWallpaperService()
        // One cold item per event is legitimate: the service includes only already-cached extras.
        val uris = List(2) { service.getWallpapers(Event.TimeElapsed) }.flatten().map { it.uri }
        val directUri =
            checkNotNull(uris.firstOrNull { it.substringBefore('#') == streamUrl }) {
                "Projectivy did not serve the direct loopback fixture"
            }
        val mpdUri =
            checkNotNull(uris.firstOrNull { Uri.parse(it).authority == "${context.packageName}.projectivy.mpd" }) {
                "Projectivy did not serve the generated MPD fixture"
            }
        assertEquals("Projectivy extraction should use only the two installed fixture IDs", setOf(directId, dashId), requestedIds.toSet())
        assertExoPlayerPlaysAndRequestsFixtures(directUri, srv, listOf(directPath), listOf(videoPath, audioPath))

        srv.clearRequests()
        assertExoPlayerPlaysAndRequestsFixtures(mpdUri, srv, listOf(videoPath, audioPath), listOf(directPath))
    }

    // These byte ranges are the real initialization and sidx ranges in the bundled
    // FFmpeg single-file DASH fixtures. A malformed manifest cannot satisfy real decoding.
    private fun dashFixtureSpec(
        videoUrl: String,
        audioUrl: String,
    ) = YouTubeDashMediaSpec(
        video =
            YouTubeDashTrackSpec(
                url = videoUrl,
                mimeType = "video/mp4",
                codecs = "avc1.640028",
                bandwidth = 4_000_000,
                width = 1920,
                height = 1080,
                frameRate = 24,
                initStart = 0,
                initEnd = 836,
                indexStart = 837,
                indexEnd = 888,
            ),
        audio =
            YouTubeDashTrackSpec(
                url = audioUrl,
                mimeType = "audio/mp4",
                codecs = "mp4a.40.2",
                bandwidth = 128_000,
                initStart = 0,
                initEnd = 764,
                indexStart = 765,
                indexEnd = 816,
            ),
        durationMs = 4_000L,
    )

    private fun isAppleWallpaperUri(raw: String): Boolean {
        val uri = Uri.parse(raw)
        return if (android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.O) {
            uri.scheme == "content" && uri.authority == "${context.packageName}.projectivy.apple"
        } else {
            uri.scheme == "https" && uri.host == "sylvan.apple.com"
        }
    }

    private fun isYouTubeWallpaperUri(uri: String): Boolean =
        uri.contains("googlevideo.com") ||
            uri.contains("projectivy.mpd") ||
            uri.contains("/yt-video-") ||
            uri.contains("/yt-stream.mp4") ||
            uri.contains("#t=")

    private fun buildTestAudioStream(
        itag: Int,
        codec: String,
        bitrate: Int,
        mediaFormat: MediaFormat,
        url: String,
    ): AudioStream {
        val itagItem = ItagItem(itag, ItagItem.ItagType.AUDIO, mediaFormat, codec)
        itagItem.setBitrate(bitrate)
        itagItem.setCodec(codec)
        return AudioStream
            .Builder()
            .setId(itag.toString())
            .setContent(url, true)
            .setMediaFormat(mediaFormat)
            .setItagItem(itagItem)
            .build()
    }

    private fun assertCompleteMixCycles(
        isYouTubeFlags: List<Boolean>,
        expectedYtPerCycle: Int,
        minCompleteCycles: Int,
        contextLabel: String,
        uris: List<String>,
    ) {
        val cycleLength = expectedYtPerCycle + 1
        val completeCycles = isYouTubeFlags.size / cycleLength
        assertTrue(
            "Expected at least $minCompleteCycles complete $expectedYtPerCycle:1 cycles ($contextLabel), got ${isYouTubeFlags.size} items: $uris",
            completeCycles >= minCompleteCycles,
        )
        for (index in 0 until (completeCycles * cycleLength)) {
            val expectedIsYouTube = (index % cycleLength) < expectedYtPerCycle
            assertEquals(
                "Unexpected source at index=$index ($contextLabel, expectedYt=$expectedIsYouTube): $uris",
                expectedIsYouTube,
                isYouTubeFlags[index],
            )
        }
    }

    private fun collectMixedUrisAfterNonYouTubeAnchor(
        service: IWallpaperProviderService,
        minItemsAfterAnchor: Int,
    ): List<String> {
        val collected = mutableListOf<String>()
        var anchorFound = false
        for (attempt in 1..40) {
            val batch = service.getWallpapers(Event.TimeElapsed).map { it.uri }
            if (!anchorFound) {
                val firstAppleIndex = batch.indexOfFirst { !isYouTubeWallpaperUri(it) }
                if (firstAppleIndex >= 0) {
                    anchorFound = true
                    collected += batch.drop(firstAppleIndex + 1)
                }
            } else {
                collected += batch
            }
            if (anchorFound && collected.size >= minItemsAfterAnchor) {
                break
            }
            SystemClock.sleep(50L)
        }
        assertTrue("Expected a non-YouTube anchor item to start clean mix cycles", anchorFound)
        return collected
    }

    private fun assertExoPlayerPlaysAndRequestsFixtures(
        wallpaperUri: String,
        server: LocalRangeMediaServer,
        expectedRequestPaths: List<String>,
        forbiddenRequestPaths: List<String>,
    ) {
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
                        setMediaItem(MediaItem.fromUri(wallpaperUri.toUri()))
                        prepare()
                        play()
                    }
            }

            assertTrue("Timed out waiting for Projectivy first frame", firstFrame.await(20, TimeUnit.SECONDS))
            assertNull("Unexpected ExoPlayer error for Projectivy wallpaper", errorRef.get())

            var posBefore = 0L
            var posAfter = 0L
            instrumentation.runOnMainSync { posBefore = requireNotNull(player).currentPosition }
            // Media3 can render a first frame while the audio track is still buffering.
            val deadline = SystemClock.elapsedRealtime() + 10_000L
            do {
                SystemClock.sleep(100L)
                instrumentation.runOnMainSync { posAfter = requireNotNull(player).currentPosition }
                assertNull("Playback failed after the first frame", errorRef.get())
            } while (posAfter - posBefore < 250L && SystemClock.elapsedRealtime() < deadline)
            assertTrue("Expected at least 250 ms of Projectivy playback ($posBefore -> $posAfter)", posAfter - posBefore >= 250L)
        } finally {
            instrumentation.runOnMainSync {
                player?.setVideoSurface(null)
                player?.release()
            }
            surface?.release()
            texture?.release()
        }

        val paths = server.recordedRequests().map { it.path }.toSet()
        for (expectedPath in expectedRequestPaths) {
            assertTrue("Expected LocalRangeMediaServer request for $expectedPath, saw $paths", expectedPath in paths)
        }
        for (forbiddenPath in forbiddenRequestPaths) {
            assertFalse("Unexpected LocalRangeMediaServer request for $forbiddenPath, saw $paths", forbiddenPath in paths)
        }
        Timber.i("Projectivy decoded frames, advanced by at least 250ms, and requested $expectedRequestPaths")
    }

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
