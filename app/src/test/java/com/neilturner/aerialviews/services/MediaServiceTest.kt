package com.neilturner.aerialviews.services

import android.content.Context
import android.net.Uri
import android.os.Bundle
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.enums.ProviderSourceType
import com.neilturner.aerialviews.models.music.MusicTrack
import com.neilturner.aerialviews.models.videos.AerialExifMetadata
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.models.videos.AerialMediaMetadata
import com.neilturner.aerialviews.providers.MediaProvider
import com.neilturner.aerialviews.providers.ProviderFetchResult
import com.neilturner.aerialviews.providers.youtube.NewPipeHelper
import com.neilturner.aerialviews.providers.youtube.NewPipeStreamExtractor
import com.neilturner.aerialviews.providers.youtube.YouTubeExtractionException
import com.neilturner.aerialviews.providers.youtube.YouTubeMediaProvider
import com.neilturner.aerialviews.providers.youtube.YouTubeThrottling
import com.neilturner.aerialviews.utils.FirebaseHelper
import io.mockk.every
import io.mockk.mockk
import io.mockk.mockkConstructor
import io.mockk.mockkObject
import io.mockk.unmockkConstructor
import io.mockk.unmockkObject
import java.io.IOException
import kotlin.random.Random
import kotlinx.coroutines.test.runTest
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNotNull
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Assertions.fail
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.schabi.newpipe.extractor.exceptions.ContentNotAvailableException

internal class MediaServiceTest {
    private val context = mockk<Context>(relaxed = true)

    @BeforeEach
    fun setUp() {
        YouTubeThrottling.clearForTest()
        mockkConstructor(Bundle::class)
        every { anyConstructed<Bundle>().putString(any(), any()) } returns Unit
        every { anyConstructed<Bundle>().keySet() } returns emptySet()
        mockkObject(FirebaseHelper)
        every { FirebaseHelper.analyticsEvent(any(), any()) } returns Unit
        mockkObject(com.neilturner.aerialviews.data.network.NetworkHelper)
        every {
            com.neilturner.aerialviews.data.network.NetworkHelper
                .isOnWifiOrEthernet(any())
        } returns false
        every { context.filesDir } returns java.io.File("/tmp")
        every { context.getDatabasePath(any()) } returns java.io.File("/tmp/test.db")
    }

    @AfterEach
    fun tearDown() {
        YouTubeThrottling.clearForTest()
        unmockkObject(com.neilturner.aerialviews.data.network.NetworkHelper)
        unmockkObject(FirebaseHelper)
        unmockkConstructor(Bundle::class)
    }

    @Test
    fun `manifest enrichment cannot erase authoritative segment identity and bounds`() = runTest {
        val segment = AerialMedia(uri = mockk(relaxed = true), source = AerialMediaSource.CUSTOM,
            metadata = AerialMediaMetadata(approvedSegmentId = "SYNTHETIC_UNIT_ONLY", approvedStartMs = 3700000, approvedEndMs = 4000000))
        val provider = object : MediaProvider(context) {
            override val type = ProviderSourceType.REMOTE
            override val enabled = true
            override suspend fun fetch() = ProviderFetchResult.Success(emptyList(), "fixture")
            override suspend fun fetchMetadata(media: List<AerialMedia>): List<AerialMedia> {
                assertTrue(media.none { it.metadata.approvedSegmentId.isNotBlank() })
                return media.map { it.copy(metadata = AerialMediaMetadata()) }
            }
        }
        val (matched, unmatched) = MediaServiceHelper.addMetadataToManifestVideos(listOf(segment), listOf(provider))
        assertEquals(listOf(segment), matched + unmatched)
    }

    @Test
    fun `returns only visual playlist when no provider exposes music`() =
        runTest {
            val service =
                MediaService(
                    context = context,
                    providers =
                        mutableListOf(
                            FakeMediaProvider(
                                context = context,
                                media = listOf(AerialMedia(mockk(relaxed = true))),
                            ),
                        ),
                    config = defaultConfig(),
                    hashFn = { "test-hash" },
                )

            val result = service.fetchMedia()

            assertEquals(1, result.mediaPlaylist.size)
            assertNull(result.musicPlaylist)
        }

    @Test
    fun `returns both playlists when provider exposes music tracks`() =
        runTest {
            val service =
                MediaService(
                    context = context,
                    providers =
                        mutableListOf(
                            FakeMediaProvider(
                                context = context,
                                media = listOf(AerialMedia(mockk(relaxed = true))),
                                tracks = listOf(MusicTrack(uri = mockk(relaxed = true))),
                            ),
                        ),
                    config = defaultConfig(),
                    hashFn = { "test-hash" },
                )

            val result = service.fetchMedia()

            assertEquals(1, result.mediaPlaylist.size)
            assertNotNull(result.musicPlaylist)
            assertEquals(1, result.musicPlaylist?.size)
        }

    @Test
    fun `returns null music playlist when providers expose no tracks`() =
        runTest {
            val service =
                MediaService(
                    context = context,
                    providers =
                        mutableListOf(
                            FakeMediaProvider(
                                context = context,
                                media = listOf(testMedia("apple-1", AerialMediaSource.APPLE)),
                                tracks = emptyList(),
                            ),
                        ),
                    config = defaultConfig(),
                    hashFn = { "test-hash" },
                )

            val result = service.fetchMedia()

            assertEquals(1, result.mediaPlaylist.size)
            assertNull(result.musicPlaylist)
        }

    @Test
    fun `filters out remote media sources when wifiOnly is true and not on wifi`() =
        runTest {
            val appleMedia = testMedia("apple-1", AerialMediaSource.APPLE)
            val localMedia = testMedia("local-1", AerialMediaSource.LOCAL)

            val service =
                MediaService(
                    context = context,
                    providers =
                        mutableListOf(
                            FakeMediaProvider(
                                context = context,
                                media = listOf(appleMedia, localMedia),
                            ),
                        ),
                    config = defaultConfig().copy(wifiOnly = true),
                    hashFn = { "test-hash" },
                )

            val result = service.fetchMedia()

            assertEquals(1, result.mediaPlaylist.size)
            assertEquals(AerialMediaSource.LOCAL, result.mediaPlaylist.nextItem().source)
        }

    @Test
    fun `weighted interleaved shuffle preserves all items and mixes sources`() {
        val media =
            listOf(
                testMedia("apple-1", AerialMediaSource.APPLE),
                testMedia("apple-2", AerialMediaSource.APPLE),
                testMedia("apple-3", AerialMediaSource.APPLE),
                testMedia("apple-4", AerialMediaSource.APPLE),
                testMedia("amazon-1", AerialMediaSource.AMAZON),
                testMedia("amazon-2", AerialMediaSource.AMAZON),
                testMedia("local-1", AerialMediaSource.LOCAL),
            )

        val shuffled = MediaServiceHelper.weightedInterleavedShuffle(media, Random(0))

        assertEquals(media.size, shuffled.size)
        assertEquals(media.toSet(), shuffled.toSet())
        assertEquals(4, shuffled.count { it.source == AerialMediaSource.APPLE })
        assertEquals(2, shuffled.count { it.source == AerialMediaSource.AMAZON })
        assertEquals(1, shuffled.count { it.source == AerialMediaSource.LOCAL })
        assertTrue(
            shuffled
                .take(4)
                .map { it.source }
                .toSet()
                .size > 1,
        )
    }

    @Test
    fun `fetchMedia with shuffle preserves curated YouTube unseen-first order`() =
        runTest {
            val curatedOrder =
                listOf("unseen-1", "unseen-2", "unseen-3", "seen-older", "seen-recent")
                    .mapIndexed { index, name -> testYouTubeMedia(name, approvedSegmentId = "seg-$index") }

            val service =
                MediaService(
                    context = context,
                    providers =
                        mutableListOf(
                            FakeMediaProvider(
                                context = context,
                                media = curatedOrder,
                            ),
                        ),
                    config = defaultConfig().copy(shuffleVideos = true),
                    hashFn = { "test-hash" },
                )

            val result = service.fetchMedia()
            val actualIds = List(result.mediaPlaylist.size) { result.mediaPlaylist.nextItem().metadata.approvedSegmentId }

            assertEquals(listOf("seg-0", "seg-1", "seg-2", "seg-3", "seg-4"), actualIds)
        }

    @Test
    fun `applyYouTubeMixWeight preserves curated YouTube order when mixed with other sources`() {
        val curatedYouTube =
            (0..3).map { index -> testYouTubeMedia("yt-$index", approvedSegmentId = "seg-$index") }
        val appleMedia = (0..3).map { index -> testMedia("apple-$index", AerialMediaSource.APPLE) }

        val mixed =
            com.neilturner.aerialviews.providers.youtube.applyYouTubeMixWeight(
                media = curatedYouTube + appleMedia,
                youtubeWeight = 2,
                random = Random(42),
            )

        val actualYouTubeOrder =
            mixed
                .filter { it.source == AerialMediaSource.YOUTUBE }
                .map { it.metadata.approvedSegmentId }
        assertEquals(listOf("seg-0", "seg-1", "seg-2", "seg-3"), actualYouTubeOrder)
    }

    @Test
    fun `bounded retries recover transient extraction failures and clear suppression`() =
        runTest {
            var attempts = 0
            val recordedBackoffs = mutableListOf<Long>()
            val extractor =
                NewPipeStreamExtractor.forTest(
                    maxAttempts = 3,
                    delayFn = { recordedBackoffs += it },
                ) { _, _, _, _, _, _ ->
                    attempts += 1
                    if (attempts < 3) {
                        throw IOException("transient socket reset #$attempts")
                    }
                    NewPipeHelper.PlaybackStreams("https://cdn.example.com/recovered.mp4")
                }

            val urls =
                extractor.extractPlaybackStreams(
                    videoPageUrl = "https://www.youtube.com/watch?v=retryok1234",
                    preferredQuality = "1080p",
                )

            assertEquals("https://cdn.example.com/recovered.mp4", urls.videoUrl)
            assertEquals(3, attempts)
            assertEquals(listOf(250L, 500L), recordedBackoffs)
            assertFalse(YouTubeThrottling.isVideoSuppressed("https://www.youtube.com/watch?v=retryok1234"))
            assertEquals(0, YouTubeThrottling.consecutiveGlobalFailuresForTest())
        }

    @Test
    fun `bounded retries stop after max attempts and temporarily suppress failing video`() =
        runTest {
            var attempts = 0
            val videoUrl = "https://www.youtube.com/watch?v=deadvideo01"
            val extractor =
                NewPipeStreamExtractor.forTest(maxAttempts = 3) { _, _, _, _, _, _ ->
                    attempts += 1
                    throw IOException("persistent network failure")
                }

            try {
                extractor.extractPlaybackStreams(videoUrl, "1080p")
                org.junit.jupiter.api.Assertions.fail<Unit>("Expected IOException")
            } catch (_: IOException) {
                // Expected after bounded retries are exhausted.
            }

            assertEquals(3, attempts)
            assertTrue(YouTubeThrottling.isVideoSuppressed(videoUrl))
            assertEquals(1, YouTubeThrottling.consecutiveGlobalFailuresForTest())

            // Subsequent attempt on the suppressed video fails fast without calling extractor.
            try {
                extractor.extractPlaybackStreams(videoUrl, "1080p")
                org.junit.jupiter.api.Assertions.fail<Unit>("Expected YouTubeExtractionException")
            } catch (_: YouTubeExtractionException) {
                // Expected fast-fail while suppressed.
            }
            assertEquals(3, attempts)
        }

    @Test
    fun `permanent extraction failures do not retry and suppress video immediately`() =
        runTest {
            var attempts = 0
            val videoUrl = "https://www.youtube.com/watch?v=removed0001"
            val extractor =
                NewPipeStreamExtractor.forTest(maxAttempts = 3) { _, _, _, _, _, _ ->
                    attempts += 1
                    throw ContentNotAvailableException("Video unavailable")
                }

            try {
                extractor.extractPlaybackStreams(videoUrl, "1080p")
                org.junit.jupiter.api.Assertions.fail<Unit>("Expected ContentNotAvailableException")
            } catch (_: ContentNotAvailableException) {
                // Expected immediate non-retryable failure.
            }

            assertEquals(1, attempts)
            assertTrue(YouTubeThrottling.isVideoSuppressed(videoUrl))
            assertTrue(YouTubeThrottling.remainingVideoSuppressionMs(videoUrl) >= 5L * 60L * 60L * 1000L)
        }

    @Test
    fun `per-video suppression expires after cooldown window`() {
        var fakeNow = 1_000_000L
        YouTubeThrottling.setClockForTest { fakeNow }

        val videoUrl = "https://www.youtube.com/watch?v=cooldown001"
        YouTubeThrottling.noteVideoExtractionFailure(videoUrl, permanent = false)
        assertTrue(YouTubeThrottling.isVideoSuppressed(videoUrl))

        fakeNow += 15L * 60L * 1000L - 1L
        assertTrue(YouTubeThrottling.isVideoSuppressed(videoUrl))

        fakeNow += 2L
        assertFalse(YouTubeThrottling.isVideoSuppressed(videoUrl))
    }

    @Test
    fun `consecutive YouTube extraction failures trip incident cooldown and block further calls`() =
        runTest {
            var attempts = 0
            val extractor =
                NewPipeStreamExtractor.forTest(maxAttempts = 1) { _, _, _, _, _, _ ->
                    attempts += 1
                    throw IOException("YouTube upstream outage")
                }

            val videoUrls =
                listOf(
                    "https://www.youtube.com/watch?v=vidfail0001",
                    "https://www.youtube.com/watch?v=vidfail0002",
                    "https://www.youtube.com/watch?v=vidfail0003",
                )
            videoUrls.forEach { url ->
                try {
                    extractor.extractPlaybackStreams(url, "1080p")
                    fail<Unit>("Expected IOException for $url")
                } catch (_: IOException) {
                    // Expected extraction failure.
                }
            }

            assertEquals(3, attempts)
            assertTrue(YouTubeThrottling.isIncidentCooldownActive())
            assertTrue(YouTubeThrottling.isYouTubeUnavailable())

            // A 4th distinct video must fail fast without hitting the network extractor.
            val fourthUrl = "https://www.youtube.com/watch?v=vidfail0004"
            try {
                extractor.extractPlaybackStreams(fourthUrl, "1080p")
                org.junit.jupiter.api.Assertions.fail<Unit>("Expected YouTubeExtractionException during incident cooldown")
            } catch (_: YouTubeExtractionException) {
                // Expected fast-fail during YouTube-wide incident cooldown.
            }
            assertEquals(3, attempts)
        }

    @Test
    fun `youtube provider skips suppressed videos and falls back cleanly in MediaService`() =
        runTest {
            val deadYt = testYouTubeMedia("deadyt00001")
            val liveYt = testYouTubeMedia("liveyt00002")
            val apple = testMedia("apple-1", AerialMediaSource.APPLE)
            val local = testMedia("local-1", AerialMediaSource.LOCAL)

            YouTubeThrottling.noteVideoExtractionFailure("deadyt00001", permanent = true)

            val ytProvider =
                YouTubeMediaProvider.forTest(
                    context = context,
                    playlistLoader = { listOf(deadYt, liveYt) },
                )
            val appleProvider = FakeMediaProvider(context = context, media = listOf(apple), sourceType = ProviderSourceType.REMOTE)
            val localProvider = FakeMediaProvider(context = context, media = listOf(local), sourceType = ProviderSourceType.LOCAL)

            val service =
                MediaService(
                    context = context,
                    providers = mutableListOf(ytProvider, appleProvider, localProvider),
                    config = defaultConfig(),
                    hashFn = { "test-hash" },
                )

            val result = service.fetchMedia()

            assertEquals(3, result.mediaPlaylist.size)
            val returnedItems = listOf(result.mediaPlaylist.nextItem(), result.mediaPlaylist.nextItem(), result.mediaPlaylist.nextItem())
            assertFalse(returnedItems.any { it.metadata.exif.description == "deadyt00001" })
            assertTrue(returnedItems.any { it.metadata.exif.description == "liveyt00002" })
            assertTrue(returnedItems.any { it.source == AerialMediaSource.APPLE })
            assertTrue(returnedItems.any { it.source == AerialMediaSource.LOCAL })
            assertNull(service.lastFetchErrorSummary)
        }

    @Test
    fun `falls back to other enabled sources when consecutive YouTube failures trip incident cooldown`() =
        runTest {
            YouTubeThrottling.noteVideoExtractionFailure("fail1", permanent = false)
            YouTubeThrottling.noteVideoExtractionFailure("fail2", permanent = false)
            YouTubeThrottling.noteVideoExtractionFailure("fail3", permanent = false)
            assertTrue(YouTubeThrottling.isIncidentCooldownActive())

            val liveYt = testYouTubeMedia("fail4")
            val apple = testMedia("apple-1", AerialMediaSource.APPLE)
            val samba = testMedia("smb-1", AerialMediaSource.SAMBA)
            val custom = testMedia("custom-1", AerialMediaSource.CUSTOM)

            var ytCatalogCalls = 0
            val ytProvider =
                YouTubeMediaProvider.forTest(
                    context = context,
                    playlistLoader = {
                        ytCatalogCalls += 1
                        listOf(liveYt)
                    },
                )
            val otherProviders =
                FakeMediaProvider(
                    context = context,
                    media = listOf(apple, samba, custom),
                )

            val service =
                MediaService(
                    context = context,
                    providers = mutableListOf(ytProvider, otherProviders),
                    config = defaultConfig(),
                    hashFn = { "test-hash" },
                )

            val result = service.fetchMedia()

            assertEquals(0, ytCatalogCalls)
            assertEquals(3, result.mediaPlaylist.size)
            val sources =
                listOf(
                    result.mediaPlaylist.nextItem().source,
                    result.mediaPlaylist.nextItem().source,
                    result.mediaPlaylist.nextItem().source,
                ).toSet()
            assertEquals(
                setOf(AerialMediaSource.APPLE, AerialMediaSource.SAMBA, AerialMediaSource.CUSTOM),
                sources,
            )
            assertNull(service.lastFetchErrorSummary)
        }

    @Test
    fun `surfaces clear non-crashing error when YouTube fails and no other sources are available`() =
        runTest {
            YouTubeThrottling.noteVideoExtractionFailure("fail1", permanent = false)
            YouTubeThrottling.noteVideoExtractionFailure("fail2", permanent = false)
            YouTubeThrottling.noteVideoExtractionFailure("fail3", permanent = false)

            val ytProvider =
                YouTubeMediaProvider.forTest(
                    context = context,
                    playlistLoader = { listOf(testYouTubeMedia("fail4")) },
                )
            val disabledLocal =
                FakeMediaProvider(
                    context = context,
                    media = listOf(testMedia("local-1", AerialMediaSource.LOCAL)),
                    enabledFlag = false,
                )

            val service =
                MediaService(
                    context = context,
                    providers = mutableListOf(ytProvider, disabledLocal),
                    config = defaultConfig(),
                    hashFn = { "test-hash" },
                )

            val result = service.fetchMedia()

            assertEquals(0, result.mediaPlaylist.size)
            val summary = service.lastFetchErrorSummary
            assertNotNull(summary)
            assertTrue(summary!!.contains("YouTube", ignoreCase = true))
        }

    private class FakeMediaProvider(
        context: Context,
        private val media: List<AerialMedia> = emptyList(),
        private val tracks: List<MusicTrack> = emptyList(),
        private val sourceType: ProviderSourceType = ProviderSourceType.LOCAL,
        private val enabledFlag: Boolean = true,
    ) : MediaProvider(context) {
        override val type: ProviderSourceType = sourceType
        override val enabled: Boolean = enabledFlag

        override suspend fun fetch(): ProviderFetchResult = ProviderFetchResult.Success(media = media, summary = "")

        override suspend fun fetchMusic(): List<MusicTrack> = tracks

        override suspend fun fetchMetadata(media: List<AerialMedia>): List<AerialMedia> = media

        override fun settingsHash(): String = "fake"
    }

    private fun defaultConfig() =
        MediaService.Config(
            removeDuplicates = false,
            ignoreNonManifestVideos = false,
            autoTimeOfDay = false,
            playlistTimeOfDayDayIncludes = emptySet(),
            playlistTimeOfDayNightIncludes = emptySet(),
            playlistCache = false,
            shuffleVideos = false,
            shuffleMusic = false,
            repeatMusic = false,
            wifiOnly = false,
        )

    private fun testMedia(
        id: String,
        source: AerialMediaSource,
    ) = AerialMedia(uri = mockk(relaxed = true, name = id), source = source)

    private fun testYouTubeMedia(
        videoId: String,
        approvedSegmentId: String = "",
    ): AerialMedia {
        val uri =
            mockk<Uri>(relaxed = true, name = videoId) {
                every { this@mockk.toString() } returns "https://www.youtube.com/watch?v=$videoId"
            }
        return AerialMedia(
            uri = uri,
            source = AerialMediaSource.YOUTUBE,
            metadata =
                AerialMediaMetadata(
                    shortDescription = "Test $videoId",
                    approvedSegmentId = approvedSegmentId,
                    exif = AerialExifMetadata(description = videoId),
                ),
        )
    }
}
