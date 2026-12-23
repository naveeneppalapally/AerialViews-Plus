package com.neilturner.aerialviews.providers.youtube

import android.content.Context
import android.util.Log
import com.neilturner.aerialviews.utils.ResponseBucket
import com.neilturner.aerialviews.utils.YouTubeDiagnosticEvidence
import com.neilturner.aerialviews.utils.YouTubeDiagnosticStage
import com.neilturner.aerialviews.youtube.core.YouTubeFailureCategory
import io.mockk.every
import io.mockk.mockk
import io.mockk.mockkStatic
import io.mockk.unmockkStatic
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.test.runTest
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Assertions.fail
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.DisplayName
import org.junit.jupiter.api.Test
import org.schabi.newpipe.extractor.downloader.Response
import org.schabi.newpipe.extractor.exceptions.HttpResponseException
import java.net.UnknownHostException

@DisplayName("YouTube Source Repository Tests")
internal class YouTubeSourceRepositoryTest {
    @BeforeEach
    fun setUp() {
        mockkStatic(Log::class)
        every { Log.i(any(), any()) } returns 0
        every { Log.i(any(), any(), any()) } returns 0
        every { Log.d(any(), any()) } returns 0
    }

    @AfterEach
    fun tearDown() {
        unmockkStatic(Log::class)
        YouTubeThrottling.clearForTest()
    }

    @Test
    @DisplayName("Should invalidate cached stream URLs when YouTube quality target changes")
    fun preloadingInvalidatesStreamUrlsWhenQualityChanges() =
        runTest {
            val now = System.currentTimeMillis()
            val cacheDao = FakeYouTubeCacheDao(buildEntries(now))
            val watchHistoryDao = FakeYouTubeWatchHistoryDao()
            val sharedPreferences =
                InMemorySharedPreferences(
                    mutableMapOf(
                        YouTubeSourceRepository.KEY_STREAM_QUALITY_SIGNATURE to streamSignature("1080p"),
                        YouTubeSourceRepository.KEY_QUALITY to "2160p",
                    ),
                )

            val context = mockk<Context>()

            val repository =
                YouTubeSourceRepository(
                    context = context,
                    cacheDao = cacheDao,
                    watchHistoryDao = watchHistoryDao,
                    sharedPreferences = sharedPreferences,
                )

            repository.preloadVideoPlayback("invalid")
            val cachedEntries = cacheDao.getAllGood()

            assertTrue(cachedEntries.isNotEmpty())
            assertTrue(cachedEntries.all { it.streamUrl.isBlank() })
            assertEquals(cacheDao.countGoodEntries(), cacheDao.invalidatedStreamUrlCount)
            assertEquals(
                streamSignature("2160p"),
                sharedPreferences.getString(YouTubeSourceRepository.KEY_STREAM_QUALITY_SIGNATURE, null),
            )
        }

    @Test
    @DisplayName("Should invalidate cached stream URLs when the stream selection strategy changes")
    fun preloadingInvalidatesStreamUrlsWhenStrategyChanges() =
        runTest {
            val now = System.currentTimeMillis()
            val cacheDao = FakeYouTubeCacheDao(buildEntries(now))
            val watchHistoryDao = FakeYouTubeWatchHistoryDao()
            val sharedPreferences =
                InMemorySharedPreferences(
                    mutableMapOf(
                        YouTubeSourceRepository.KEY_STREAM_QUALITY_SIGNATURE to "2160p|videoOnly=true",
                        YouTubeSourceRepository.KEY_QUALITY to "2160p",
                    ),
                )

            val context = mockk<Context>()

            val repository =
                YouTubeSourceRepository(
                    context = context,
                    cacheDao = cacheDao,
                    watchHistoryDao = watchHistoryDao,
                    sharedPreferences = sharedPreferences,
                )

            repository.preloadVideoPlayback("invalid")
            val cachedEntries = cacheDao.getAllGood()

            assertTrue(cachedEntries.isNotEmpty())
            assertTrue(cachedEntries.all { it.streamUrl.isBlank() })
            assertEquals(cacheDao.countGoodEntries(), cacheDao.invalidatedStreamUrlCount)
            assertEquals(
                streamSignature("2160p"),
                sharedPreferences.getString(YouTubeSourceRepository.KEY_STREAM_QUALITY_SIGNATURE, null),
            )
        }

    @Test
    @DisplayName("insertIgnore preserves the stored row on conflict")
    fun testInsertIgnorePreservesExistingRow() =
        runTest {
            val now = System.currentTimeMillis()
            val cacheDao =
                FakeYouTubeCacheDao(
                    mutableListOf(
                        YouTubeCacheEntity(
                            videoId = "shared1",
                            videoPageUrl = "https://www.youtube.com/watch?v=shared1",
                            streamUrl = "https://cdn.example.com/shared1.mp4",
                            title = "Ambient drone footage",
                            uploaderName = "Drone Channel",
                            durationSeconds = 600,
                            categoryKey = "drone",
                            streamUrlExpiresAt = now + 86_400_000L,
                            searchCachedAt = now,
                            searchQuery = "4k drone aerial",
                            isBad = false,
                            lastPlayedAt = 0L,
                        ),
                    ),
                )

            val results =
                cacheDao.insertIgnore(
                    listOf(
                        YouTubeCacheEntity(
                            videoId = "shared1",
                            videoPageUrl = "https://www.youtube.com/watch?v=shared1",
                            streamUrl = "https://cdn.example.com/shared1-new.mp4",
                            title = "Ambient nature footage",
                            uploaderName = "Nature Channel",
                            durationSeconds = 600,
                            categoryKey = "nature",
                            streamUrlExpiresAt = now + 86_400_000L,
                            searchCachedAt = now,
                            searchQuery = "4k nature aerial",
                            isBad = false,
                            lastPlayedAt = 0L,
                        ),
                    ),
                )

            assertEquals(listOf(-1L), results)
            assertEquals("drone", cacheDao.getAllGood().single().categoryKey)
        }

    @Test
    @DisplayName("Should throw BotBlocked without network while blocked with blank URL")
    fun testBlockedResolveMakesNoNetworkCalls() =
        runTest {
            val metadataEntry =
                YouTubeCacheEntity(
                    videoId = "metavideo1",
                    videoPageUrl = "https://www.youtube.com/watch?v=metavideo1",
                    streamUrl = "",
                    title = "Ambient forest real footage",
                    uploaderName = "Fake Nature Channel",
                    durationSeconds = 600,
                    categoryKey = "nature",
                    streamUrlExpiresAt = 0L,
                    searchCachedAt = System.currentTimeMillis(),
                    searchQuery = "4K aerial nature ambient",
                )
            val cacheDao = FakeYouTubeCacheDao(mutableListOf(metadataEntry))
            val extractor = FakeStreamExtractor()
            val repository =
                YouTubeSourceRepository(
                    context = mockk(),
                    cacheDao = cacheDao,
                    watchHistoryDao = FakeYouTubeWatchHistoryDao(),
                    sharedPreferences = freshPrefs(),
                    extractor = extractor,
                )
            YouTubeThrottling.noteBotBlock()

            try {
                repository.resolveVideoPlayback("https://www.youtube.com/watch?v=metavideo1")
                fail("Expected YouTubeBotBlockedException")
            } catch (exception: YouTubeBotBlockedException) {
                // Expected: fail fast, no 25s burn.
            }
            assertEquals(0, extractor.extractionCalls)
            // Blank-URL guard must not poison the row for later retry.
            assertEquals(1, cacheDao.countGoodEntries())
        }

    @Test
    @DisplayName("Should preserve Projectivy YouTube UHD quality targets")
    fun testProjectivyPlaybackResolutionQualityFor() {
        assertEquals("2160p", YouTubeSourceRepository.projectivyPlaybackResolutionQualityFor("best"))
        assertEquals("2160p", YouTubeSourceRepository.projectivyPlaybackResolutionQualityFor("2160p"))
        assertEquals("1440p", YouTubeSourceRepository.projectivyPlaybackResolutionQualityFor("1440p"))
        assertEquals("1080p", YouTubeSourceRepository.projectivyPlaybackResolutionQualityFor("1080p"))
        assertEquals("720p", YouTubeSourceRepository.projectivyPlaybackResolutionQualityFor("720p"))
        assertEquals("2160p", YouTubeSourceRepository.projectivyPlaybackResolutionQualityFor("  "))
    }

    @Test
    @DisplayName("Should cache and reuse DASH byte-range metadata for Projectivy playback")
    fun testProjectivyPreloadCachesDashMetadata() =
        runTest {
            val now = System.currentTimeMillis()
            val dashSpec =
                YouTubeDashMediaSpec(
                    video =
                        YouTubeDashTrackSpec(
                            url = "https://rr3---sn-gwpa.googlevideo.com/videoplayback?itag=315&mime=video%2Fwebm",
                            mimeType = "video/webm",
                            codecs = "vp9",
                            bandwidth = 12_000_000,
                            width = 3840,
                            height = 2160,
                            frameRate = 60,
                            initStart = 0,
                            initEnd = 200,
                            indexStart = 201,
                            indexEnd = 1200,
                        ),
                    durationMs = 600_000L,
                )
            val cacheDao =
                FakeYouTubeCacheDao(
                    mutableListOf(
                        YouTubeCacheEntity(
                            videoId = "dashvid1",
                            videoPageUrl = "https://www.youtube.com/watch?v=dashvid1",
                            streamUrl = "https://rr3---sn-gwpa.googlevideo.com/videoplayback?itag=315&mime=video%2Fwebm",
                            title = "DASH Video",
                            durationSeconds = 600,
                            streamUrlExpiresAt = now + 86_400_000L,
                            searchCachedAt = now,
                            dashMetadataJson = "",
                        ),
                    ),
                )
            val extractor =
                object : StreamExtractor {
                    var calls = 0

                    override suspend fun extractPlaybackStreams(
                        videoPageUrl: String,
                        preferredQuality: String,
                        preferVideoOnly: Boolean,
                        allowAdaptiveManifests: Boolean,
                        preferAdaptiveManifests: Boolean,
                        preferManifests: Boolean,
                    ): YouTubePlaybackUrls {
                        calls += 1
                        return YouTubePlaybackUrls(
                            videoUrl = dashSpec.video.url,
                            dashMediaSpec = dashSpec,
                        )
                    }
                }
            val repository =
                YouTubeSourceRepository(
                    context = mockk(),
                    cacheDao = cacheDao,
                    watchHistoryDao = FakeYouTubeWatchHistoryDao(),
                    sharedPreferences = freshPrefs(),
                    extractor = extractor,
                )

            val first = repository.preloadProjectivyPlayback("https://www.youtube.com/watch?v=dashvid1")
            assertEquals(1, extractor.calls)
            assertEquals(dashSpec, first?.dashMediaSpec)

            val second = repository.getCachedProjectivyPlayback("https://www.youtube.com/watch?v=dashvid1")
            assertEquals(1, extractor.calls)
            assertEquals(dashSpec, second?.dashMediaSpec)
        }

    @Test
    @DisplayName("Should invalidate cached stream URLs when HDR playback mode changes")
    fun preloadingInvalidatesStreamUrlsWhenHdrModeChanges() =
        runTest {
            val now = System.currentTimeMillis()
            val cacheDao = FakeYouTubeCacheDao(buildEntries(now))
            val watchHistoryDao = FakeYouTubeWatchHistoryDao()
            val sharedPreferences =
                InMemorySharedPreferences(
                    mutableMapOf(
                        YouTubeSourceRepository.KEY_STREAM_QUALITY_SIGNATURE to streamSignature("2160p"),
                        YouTubeSourceRepository.KEY_QUALITY to "2160p",
                        YouTubeSourceRepository.KEY_HDR_MODE to "on",
                    ),
                )

            val repository =
                YouTubeSourceRepository(
                    context = mockk(),
                    cacheDao = cacheDao,
                    watchHistoryDao = watchHistoryDao,
                    sharedPreferences = sharedPreferences,
                )

            repository.preloadVideoPlayback("invalid")
            val cachedEntries = cacheDao.getAllGood()

            assertTrue(cachedEntries.all { it.streamUrl.isBlank() })
            assertEquals(cacheDao.countGoodEntries(), cacheDao.invalidatedStreamUrlCount)
            assertEquals(
                "${streamSignature("2160p")}|hdr=on",
                sharedPreferences.getString(YouTubeSourceRepository.KEY_STREAM_QUALITY_SIGNATURE, null),
            )
        }

    @Test
    @DisplayName("Should not extract a second time when cached Projectivy preload extraction fails")
    fun preloadProjectivyPlaybackDoesNotDoubleExtractOnFailure() =
        runTest {
            val now = System.currentTimeMillis()
            val entryWithoutStream = buildEntries(now).first().copy(streamUrl = "")
            val cacheDao = FakeYouTubeCacheDao(mutableListOf(entryWithoutStream))
            val failingExtractor =
                object : StreamExtractor {
                    var calls = 0

                    override suspend fun extractPlaybackStreams(
                        videoPageUrl: String,
                        preferredQuality: String,
                        preferVideoOnly: Boolean,
                        allowAdaptiveManifests: Boolean,
                        preferAdaptiveManifests: Boolean,
                        preferManifests: Boolean,
                    ): YouTubePlaybackUrls {
                        calls += 1
                        return YouTubePlaybackUrls(videoUrl = "")
                    }
                }
            val repository =
                YouTubeSourceRepository(
                    context = mockk(),
                    cacheDao = cacheDao,
                    watchHistoryDao = FakeYouTubeWatchHistoryDao(),
                    sharedPreferences = freshPrefs(),
                    extractor = failingExtractor,
                )

            val result = repository.preloadProjectivyPlayback("https://www.youtube.com/watch?v=video1")
            assertEquals(null, result)
            assertEquals(1, failingExtractor.calls)

            // When an existing fresh cached URL is present and re-extraction fails, reuse cached once.
            val cacheDaoWithFresh = FakeYouTubeCacheDao(buildEntries(now).take(1).toMutableList())
            failingExtractor.calls = 0
            val repoWithFresh =
                YouTubeSourceRepository(
                    context = mockk(),
                    cacheDao = cacheDaoWithFresh,
                    watchHistoryDao = FakeYouTubeWatchHistoryDao(),
                    sharedPreferences = freshPrefs(),
                    extractor = failingExtractor,
                )
            val cachedFallback = repoWithFresh.preloadProjectivyPlayback("https://www.youtube.com/watch?v=video1")
            assertEquals("https://cdn.example.com/video1.mp4", cachedFallback?.streamUrl)
            assertEquals(1, failingExtractor.calls)
        }

    @Test
    fun `foreground resolution keeps real extractor HTTP response without another extraction or leaking its URL`() =
        runTest {
            val url = "https://fixture.invalid/watch?v=localtest01"
            val denied = HttpResponseException(Response(403, "Forbidden", emptyMap(), "", "https://fixture.invalid/private?sig=secret429"))
            val extractor = mockk<StreamExtractor>()
            var calls = 0
            io.mockk.coEvery { extractor.extractPlaybackStreams(any(), any(), any(), any(), any(), any()) } answers {
                calls++
                throw denied
            }
            val repo =
                YouTubeSourceRepository(
                    mockk(),
                    FakeYouTubeCacheDao(mutableListOf()),
                    FakeYouTubeWatchHistoryDao(),
                    freshPrefs(),
                    extractor,
                )
            val caught = runCatching { repo.resolveVideoPlayback(url) }.exceptionOrNull()
            assertTrue(caught is YouTubeSourceException)
            val evidence = YouTubeDiagnosticEvidence.from(caught, YouTubeDiagnosticStage.STREAM_EXTRACTION)
            assertEquals(YouTubeFailureCategory.HTTP_403, evidence.reason)
            assertEquals(ResponseBucket.HTTP_403, evidence.response)
            assertEquals(1, calls)
            assertTrue(evidence.fields.none { it.second.name.contains("secret") || it.second.name.contains("fixture") })
        }

    @Test
    fun `invalid input keeps metadata evidence and never calls the extractor`() =
        runTest {
            val extractor = mockk<StreamExtractor>()
            val repo =
                YouTubeSourceRepository(
                    mockk(),
                    FakeYouTubeCacheDao(mutableListOf()),
                    FakeYouTubeWatchHistoryDao(),
                    freshPrefs(),
                    extractor,
                )
            val caught = runCatching { repo.resolveVideoPlayback("invalid") }.exceptionOrNull()
            val evidence = YouTubeDiagnosticEvidence.from(caught, YouTubeDiagnosticStage.STREAM_EXTRACTION)
            assertEquals(YouTubeFailureCategory.INVALID_VIDEO_INPUT, evidence.reason)
            assertEquals(YouTubeDiagnosticStage.METADATA_EXTRACTION, evidence.stage)
            io.mockk.coVerify(exactly = 0) { extractor.extractPlaybackStreams(any(), any(), any(), any(), any(), any()) }
        }

    @Test
    fun `wallpaper acquisition preserves nested DNS evidence and does not convert cancellation into a failure`() =
        runTest {
            val extractor = mockk<StreamExtractor>()
            val dns = UnknownHostException("private-host-not-for-report")
            val url = "https://fixture.invalid/watch?v=localtest01"
            io.mockk.coEvery { extractor.extractPlaybackStreams(any(), any(), any(), any(), any(), any()) } throws
                YouTubeSourceException("wrapper", dns)
            val repo =
                YouTubeSourceRepository(
                    mockk(),
                    FakeYouTubeCacheDao(mutableListOf()),
                    FakeYouTubeWatchHistoryDao(),
                    freshPrefs(),
                    extractor,
                )
            var failures = 0
            val wallpaper =
                repo.preloadProjectivyPlayback(url) { failure ->
                    failures++
                    assertEquals(
                        YouTubeFailureCategory.DNS_FAILURE,
                        YouTubeDiagnosticEvidence.from(failure, YouTubeDiagnosticStage.STREAM_EXTRACTION).reason,
                    )
                }
            assertEquals(null, wallpaper)
            assertEquals(1, failures)

            io.mockk.coEvery { extractor.extractPlaybackStreams(any(), any(), any(), any(), any(), any()) } throws CancellationException()
            assertTrue(runCatching { repo.preloadProjectivyPlayback(url) { failures++ } }.exceptionOrNull() is CancellationException)
            assertTrue(runCatching { repo.resolveVideoPlayback(url) }.exceptionOrNull() is CancellationException)
            assertEquals(1, failures)
        }

    private fun streamSignature(quality: String): String =
        "$quality|videoOnly=true|selector=v${YouTubeSourceRepository.STREAM_SELECTION_STRATEGY_VERSION}"

    private fun buildEntries(now: Long): MutableList<YouTubeCacheEntity> =
        (1..200)
            .map { index ->
                YouTubeCacheEntity(
                    videoId = "video$index",
                    videoPageUrl = "https://www.youtube.com/watch?v=video$index",
                    streamUrl = "https://cdn.example.com/video$index.mp4",
                    title = "Ambient nature video $index",
                    uploaderName = "channel$index",
                    durationSeconds = 600,
                    categoryKey = "nature",
                    streamUrlExpiresAt = now + 86_400_000L,
                    searchCachedAt = now,
                    searchQuery = "4K aerial nature ambient",
                    isBad = false,
                    lastPlayedAt = 0L,
                )
            }.toMutableList()

    private fun freshPrefs(): InMemorySharedPreferences =
        InMemorySharedPreferences(
            mutableMapOf(
                YouTubeSourceRepository.KEY_STREAM_QUALITY_SIGNATURE to streamSignature("best"),
                YouTubeSourceRepository.KEY_QUALITY to "best",
            ),
        )

    private class FakeStreamExtractor : StreamExtractor {
        var extractionCalls = 0
            private set

        override suspend fun extractPlaybackStreams(
            videoPageUrl: String,
            preferredQuality: String,
            preferVideoOnly: Boolean,
            allowAdaptiveManifests: Boolean,
            preferAdaptiveManifests: Boolean,
            preferManifests: Boolean,
        ): YouTubePlaybackUrls {
            extractionCalls += 1
            val videoId = videoPageUrl.substringAfter("v=").substringBefore("&").ifBlank { "unknown" }
            return YouTubePlaybackUrls(videoUrl = "https://cdn.example.com/$videoId.mp4")
        }
    }
}
