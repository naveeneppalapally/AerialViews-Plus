package com.neilturner.aerialviews.services

import android.content.Context
import android.net.Uri
import android.os.Bundle
import com.neilturner.aerialviews.data.PlaylistCacheRepository
import com.neilturner.aerialviews.data.network.NetworkHelper
import com.neilturner.aerialviews.models.MediaPlaylist
import com.neilturner.aerialviews.models.TimeOfDayFilter
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.enums.AerialMediaType
import com.neilturner.aerialviews.models.enums.ProviderSourceType
import com.neilturner.aerialviews.models.enums.TimeOfDay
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
import io.mockk.Runs
import io.mockk.coEvery
import io.mockk.every
import io.mockk.just
import io.mockk.mockk
import io.mockk.mockkConstructor
import io.mockk.mockkObject
import io.mockk.slot
import io.mockk.unmockkConstructor
import io.mockk.unmockkObject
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
import java.io.IOException
import kotlin.random.Random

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
    fun `surfaces clear non-crashing error when YouTube fails and no other sources are available`() =
        runTest {
            YouTubeThrottling.noteVideoExtractionFailure("fail0000001", permanent = false)
            YouTubeThrottling.noteVideoExtractionFailure("fail0000002", permanent = false)
            YouTubeThrottling.noteVideoExtractionFailure("fail0000003", permanent = false)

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

    @Test
    fun `falls back to other enabled sources when consecutive YouTube failures trip incident cooldown`() =
        runTest {
            YouTubeThrottling.noteVideoExtractionFailure("fail0000001", permanent = false)
            YouTubeThrottling.noteVideoExtractionFailure("fail0000002", permanent = false)
            YouTubeThrottling.noteVideoExtractionFailure("fail0000003", permanent = false)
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
                    requireNotNull(result.mediaPlaylist.nextItem()).source,
                    requireNotNull(result.mediaPlaylist.nextItem()).source,
                    requireNotNull(result.mediaPlaylist.nextItem()).source,
                ).toSet()
            assertEquals(
                setOf(AerialMediaSource.APPLE, AerialMediaSource.SAMBA, AerialMediaSource.CUSTOM),
                sources,
            )
            assertNull(service.lastFetchErrorSummary)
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
            val returnedItems =
                listOf(
                    result.mediaPlaylist.nextItem(),
                    result.mediaPlaylist.nextItem(),
                    result.mediaPlaylist.nextItem(),
                ).filterNotNull()
            assertFalse(returnedItems.any { it.metadata.exif.description == "deadyt00001" })
            assertTrue(returnedItems.any { it.metadata.exif.description == "liveyt00002" })
            assertTrue(returnedItems.any { it.source == AerialMediaSource.APPLE })
            assertTrue(returnedItems.any { it.source == AerialMediaSource.LOCAL })
            assertNull(service.lastFetchErrorSummary)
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
                org.junit.jupiter.api.Assertions
                    .fail<Unit>("Expected YouTubeExtractionException during incident cooldown")
            } catch (_: YouTubeExtractionException) {
                // Expected fast-fail during YouTube-wide incident cooldown.
            }
            assertEquals(3, attempts)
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
                org.junit.jupiter.api.Assertions
                    .fail<Unit>("Expected ContentNotAvailableException")
            } catch (_: ContentNotAvailableException) {
                // Expected immediate non-retryable failure.
            }

            assertEquals(1, attempts)
            assertTrue(YouTubeThrottling.isVideoSuppressed(videoUrl))
            assertTrue(YouTubeThrottling.remainingVideoSuppressionMs(videoUrl) >= 5L * 60L * 60L * 1000L)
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
                org.junit.jupiter.api.Assertions
                    .fail<Unit>("Expected IOException")
            } catch (_: IOException) {
                // Expected after bounded retries are exhausted.
            }

            assertEquals(3, attempts)
            assertTrue(YouTubeThrottling.isVideoSuppressed(videoUrl))
            assertEquals(1, YouTubeThrottling.consecutiveGlobalFailuresForTest())

            // Subsequent attempt on the suppressed video fails fast without calling extractor.
            try {
                extractor.extractPlaybackStreams(videoUrl, "1080p")
                org.junit.jupiter.api.Assertions
                    .fail<Unit>("Expected YouTubeExtractionException")
            } catch (_: YouTubeExtractionException) {
                // Expected fast-fail while suppressed.
            }
            assertEquals(3, attempts)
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
    fun `applyYouTubeMixWeight groups all AerialViews sources into one bucket with 1-4-8 ratios`() {
        val youtube = (1..24).map { idx -> testYouTubeMedia("yt-$idx", approvedSegmentId = "seg-$idx") }
        val aerialViews =
            listOf(
                testMedia("apple-1", AerialMediaSource.APPLE),
                testMedia("amazon-1", AerialMediaSource.AMAZON),
                testMedia("comm1-1", AerialMediaSource.COMM1),
                testMedia("comm2-1", AerialMediaSource.COMM2),
            )

        val balanced =
            com.neilturner.aerialviews.providers.youtube.applyYouTubeMixWeight(
                media = youtube + aerialViews,
                youtubeWeight = 1,
            )
        assertEquals(
            listOf(true, false, true, false, true, false, true, false),
            balanced.take(8).map { it.source == AerialMediaSource.YOUTUBE },
        )

        val moreYouTube =
            com.neilturner.aerialviews.providers.youtube.applyYouTubeMixWeight(
                media = youtube + aerialViews,
                youtubeWeight = 2,
            )
        assertEquals(4, moreYouTube.take(5).count { it.source == AerialMediaSource.YOUTUBE })
        assertEquals(1, moreYouTube.take(5).count { it.source != AerialMediaSource.YOUTUBE })
        assertEquals(1, moreYouTube.drop(5).take(5).count { it.source != AerialMediaSource.YOUTUBE })

        val mostlyYouTube =
            com.neilturner.aerialviews.providers.youtube.applyYouTubeMixWeight(
                media = youtube + aerialViews,
                youtubeWeight = 3,
            )
        assertEquals(8, mostlyYouTube.take(9).count { it.source == AerialMediaSource.YOUTUBE })
        assertEquals(1, mostlyYouTube.take(9).count { it.source != AerialMediaSource.YOUTUBE })
        assertEquals(AerialMediaSource.AMAZON, mostlyYouTube[17].source)
    }

    @Test
    fun `NonYouTubePlayHistory prioritizes unseen items across restarts and spaces adjacent scenes`() {
        fun clip(
            id: String,
            source: AerialMediaSource,
            scene: com.neilturner.aerialviews.models.enums.SceneType,
        ): AerialMedia {
            val uri =
                mockk<Uri>(relaxed = true, name = id) {
                    every { this@mockk.toString() } returns "https://cdn.example.com/$id.mov"
                }
            return AerialMedia(
                uri = uri,
                source = source,
                metadata = AerialMediaMetadata(title = id, scene = scene),
            )
        }

        val clips =
            listOf(
                clip("a1", AerialMediaSource.APPLE, com.neilturner.aerialviews.models.enums.SceneType.NATURE),
                clip("a2", AerialMediaSource.APPLE, com.neilturner.aerialviews.models.enums.SceneType.NATURE),
                clip("z1", AerialMediaSource.AMAZON, com.neilturner.aerialviews.models.enums.SceneType.CITY),
                clip("c1", AerialMediaSource.COMM1, com.neilturner.aerialviews.models.enums.SceneType.SEA),
            )

        val history =
            mapOf(
                "https://cdn.example.com/a1.mov" to
                    com.neilturner.aerialviews.data.NonYouTubePlayHistory
                        .MediaPlayRecord(playCount = 1, lastPlayedAt = 1_000L),
                "https://cdn.example.com/z1.mov" to
                    com.neilturner.aerialviews.data.NonYouTubePlayHistory
                        .MediaPlayRecord(playCount = 2, lastPlayedAt = 2_000L),
            )

        val ordered =
            com.neilturner.aerialviews.data.NonYouTubePlayHistory.orderMediaWithHistory(
                media = clips,
                history = history,
                shuffle = true,
                random = Random(7),
            )

        // All unseen clips (playCount 0: a2, c1) come strictly ahead of playCount 1 (a1), then playCount 2 (z1).
        assertEquals(setOf("a2", "c1"), ordered.take(2).map { it.metadata.title }.toSet())
        assertEquals("a1", ordered[2].metadata.title)
        assertEquals("z1", ordered[3].metadata.title)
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
            val actualIds = List(result.mediaPlaylist.size) { requireNotNull(result.mediaPlaylist.nextItem()).metadata.approvedSegmentId }

            assertEquals(listOf("seg-0", "seg-1", "seg-2", "seg-3", "seg-4"), actualIds)
        }

    @Test
    fun `manifest enrichment cannot erase authoritative segment identity and bounds`() =
        runTest {
            val segment =
                AerialMedia(
                    uri = mockk(relaxed = true),
                    source = AerialMediaSource.CUSTOM,
                    metadata =
                        AerialMediaMetadata(
                            approvedSegmentId = "SYNTHETIC_UNIT_ONLY",
                            approvedStartMs = 3700000,
                            approvedEndMs = 4000000,
                        ),
                )
            val provider =
                object : MediaProvider(context) {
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
            assertEquals(AerialMediaSource.LOCAL, result.mediaPlaylist.nextItem()?.source)
        }

    /**
     * Regression: with the playlist cache enabled, the cached list is the source of both the cached
     * size and the chunk offsets, so remote items must never reach it. They previously did, while
     * the read path filtered them out in SQL, which left the size counting items the chunk query
     * could not return.
     */
    @Test
    fun `cache path never caches remote media when wifiOnly is true and not on wifi`() =
        runTest {
            val cachedItems = slot<List<AerialMedia>>()
            mockkConstructor(PlaylistCacheRepository::class)

            try {
                coEvery { anyConstructed<PlaylistCacheRepository>().isCacheValid(any(), any()) } returns false
                coEvery { anyConstructed<PlaylistCacheRepository>().getCachedPlaylist(any()) } returns null
                coEvery {
                    anyConstructed<PlaylistCacheRepository>()
                        .cachePlaylist(capture(cachedItems), any(), any(), any())
                } just Runs

                val remoteProvider =
                    FakeMediaProvider(
                        context = context,
                        media = listOf(testMedia("apple-1", AerialMediaSource.APPLE)),
                        sourceType = ProviderSourceType.REMOTE,
                    )
                val localProvider =
                    FakeMediaProvider(
                        context = context,
                        media = listOf(testMedia("local-1", AerialMediaSource.LOCAL)),
                    )

                val service =
                    MediaService(
                        context = context,
                        providers = mutableListOf(remoteProvider, localProvider),
                        config = defaultConfig().copy(playlistCache = true, wifiOnly = true),
                        hashFn = { "test-hash" },
                    )

                val result = service.fetchMedia()

                // Remote providers are excluded before anything is fetched.
                assertEquals(0, remoteProvider.fetchCount, "Remote provider must not be contacted off WiFi")
                assertEquals(1, localProvider.fetchCount)

                assertEquals(1, cachedItems.captured.size)
                assertTrue(
                    cachedItems.captured.none { it.source.requiresNetwork },
                    "Cached playlist must not contain network sources: ${cachedItems.captured.map { it.source }}",
                )

                assertEquals(1, result.mediaPlaylist.size)
                assertEquals(AerialMediaSource.LOCAL, result.mediaPlaylist.nextItem()?.source)
            } finally {
                unmockkConstructor(PlaylistCacheRepository::class)
            }
        }

    @Test
    fun `cache path keeps remote media on wifi`() =
        runTest {
            every { NetworkHelper.isOnWifiOrEthernet(any()) } returns true

            val cachedItems = slot<List<AerialMedia>>()
            mockkConstructor(PlaylistCacheRepository::class)

            try {
                coEvery { anyConstructed<PlaylistCacheRepository>().isCacheValid(any(), any()) } returns false
                coEvery { anyConstructed<PlaylistCacheRepository>().getCachedPlaylist(any()) } returns null
                coEvery {
                    anyConstructed<PlaylistCacheRepository>()
                        .cachePlaylist(capture(cachedItems), any(), any(), any())
                } just Runs

                val service =
                    MediaService(
                        context = context,
                        providers =
                            mutableListOf(
                                FakeMediaProvider(
                                    context = context,
                                    media =
                                        listOf(
                                            testMedia("apple-1", AerialMediaSource.APPLE),
                                            testMedia("local-1", AerialMediaSource.LOCAL),
                                        ),
                                    sourceType = ProviderSourceType.REMOTE,
                                ),
                            ),
                        config = defaultConfig().copy(playlistCache = true, wifiOnly = true),
                        hashFn = { "test-hash" },
                    )

                val result = service.fetchMedia()

                assertEquals(2, cachedItems.captured.size)
                assertTrue(cachedItems.captured.any { it.source.requiresNetwork })
                assertEquals(2, result.mediaPlaylist.size)
            } finally {
                unmockkConstructor(PlaylistCacheRepository::class)
            }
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
    fun `cache stores the full playlist and reads it back through the current filter`() =
        runTest {
            val cachedItems = slot<List<AerialMedia>>()
            val lookupFilter = slot<TimeOfDayFilter>()
            val readFilter = slot<TimeOfDayFilter>()
            mockkConstructor(PlaylistCacheRepository::class)

            try {
                coEvery {
                    anyConstructed<PlaylistCacheRepository>().isCacheValid(any(), capture(lookupFilter))
                } returns false
                coEvery {
                    anyConstructed<PlaylistCacheRepository>().getCachedPlaylist(capture(readFilter))
                } returns null
                coEvery {
                    anyConstructed<PlaylistCacheRepository>()
                        .cachePlaylist(capture(cachedItems), any(), any(), any())
                } just Runs

                val service =
                    MediaService(
                        context = context,
                        providers =
                            mutableListOf(
                                FakeMediaProvider(
                                    context = context,
                                    media =
                                        listOf(
                                            testMedia("day-1", timeOfDay = TimeOfDay.DAY),
                                            testMedia("night-1", timeOfDay = TimeOfDay.NIGHT),
                                        ),
                                ),
                            ),
                        config =
                            defaultConfig().copy(
                                autoTimeOfDay = true,
                                playlistCache = true,
                                playlistTimeOfDayDayIncludes = setOf("SUNRISE"),
                            ),
                        hashFn = { "test-hash" },
                        periodProvider = { TimeOfDay.DAY },
                    )

                val result = service.fetchMedia()

                // The cache must hold the whole playlist; the time of day is applied on read so a
                // period change does not force a refetch.
                assertEquals(
                    listOf("day-1", "night-1"),
                    cachedItems.captured.map { it.metadata.title },
                    "Expected both videos to be cached",
                )

                val expectedAllowed = setOf(TimeOfDay.UNKNOWN, TimeOfDay.DAY, TimeOfDay.SUNRISE)
                assertEquals(expectedAllowed, lookupFilter.captured.allowed)
                assertEquals(expectedAllowed, readFilter.captured.allowed)

                // The mocked read-back returns null, so the in-memory fallback still filters.
                assertEquals(1, result.mediaPlaylist.size)
                val next = result.mediaPlaylist.nextItem()
                assertEquals("day-1", next?.metadata?.title)
            } finally {
                unmockkConstructor(PlaylistCacheRepository::class)
            }
        }

    @Test
    fun `filter is applied in memory and the period is evaluated once when the cache is off`() =
        runTest {
            var periodEvaluations = 0

            val service =
                MediaService(
                    context = context,
                    providers =
                        mutableListOf(
                            FakeMediaProvider(
                                context = context,
                                media =
                                    listOf(
                                        testMedia("day-1", timeOfDay = TimeOfDay.DAY),
                                        testMedia("night-1", timeOfDay = TimeOfDay.NIGHT),
                                        testMedia("unknown-1", timeOfDay = TimeOfDay.UNKNOWN),
                                    ),
                            ),
                        ),
                    config =
                        defaultConfig().copy(
                            autoTimeOfDay = true,
                            playlistTimeOfDayDayIncludes = setOf("SUNRISE"),
                        ),
                    hashFn = { "test-hash" },
                    periodProvider = {
                        periodEvaluations++
                        TimeOfDay.DAY
                    },
                )

            val result = service.fetchMedia()

            assertEquals(1, periodEvaluations)
            assertEquals(listOf("day-1", "unknown-1"), result.mediaPlaylist.titles())
        }

    @Test
    fun `falls back to the unfiltered list when no video matches the period`() =
        runTest {
            val service =
                MediaService(
                    context = context,
                    providers =
                        mutableListOf(
                            FakeMediaProvider(
                                context = context,
                                media = listOf(testMedia("day-1", timeOfDay = TimeOfDay.DAY)),
                            ),
                        ),
                    config =
                        defaultConfig().copy(
                            autoTimeOfDay = true,
                            playlistTimeOfDayNightIncludes = emptySet(),
                        ),
                    hashFn = { "test-hash" },
                    periodProvider = { TimeOfDay.NIGHT },
                )

            val result = service.fetchMedia()

            assertEquals(listOf("day-1"), result.mediaPlaylist.titles())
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

        var fetchCount: Int = 0
            private set

        override suspend fun fetch(): ProviderFetchResult {
            fetchCount++
            return ProviderFetchResult.Success(media = media, summary = "")
        }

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
        source: AerialMediaSource = AerialMediaSource.LOCAL,
        type: AerialMediaType = AerialMediaType.VIDEO,
        timeOfDay: TimeOfDay = TimeOfDay.UNKNOWN,
    ) = AerialMedia(
        uri = mockk(relaxed = true, name = id),
        type = type,
        source = source,
        metadata = AerialMediaMetadata(timeOfDay = timeOfDay, title = id),
    )

    private fun MediaPlaylist.titles(): List<String?> = List(size) { nextItem()?.metadata?.title }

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
