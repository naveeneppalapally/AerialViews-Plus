package com.neilturner.aerialviews.providers.curated

import androidx.core.net.toUri
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.models.videos.AerialMediaMetadata
import com.neilturner.aerialviews.providers.youtube.StreamExtractor
import com.neilturner.aerialviews.providers.youtube.YouTubePlaybackUrls
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class CatalogPlaybackQualityTest {
    @Test fun preloadKeepsCanonicalIdentityAndInvalidatesOnQualityChange() =
        runBlocking<Unit> {
            val context = InstrumentationRegistry.getInstrumentation().targetContext
            val originalQuality = YouTubeVideoPrefs.quality
            val repo = CuratedRepository.get(context)
            val input =
                AerialMedia(
                    uri = "https://www.youtube.com/watch?v=KLMNOPQRSTU".toUri(),
                    source = AerialMediaSource.YOUTUBE,
                    metadata =
                        AerialMediaMetadata(approvedSegmentId = "SYNTHETIC_PRELOAD_ONLY", approvedStartMs = 2240, approvedEndMs = 92240),
                )
            val before = CuratedDatabase.get(context).dao().ledger()
            var calls = 0
            val extractor =
                object : StreamExtractor {
                    override suspend fun extractPlaybackStreams(
                        videoPageUrl: String,
                        preferredQuality: String,
                        preferVideoOnly: Boolean,
                        allowAdaptiveManifests: Boolean,
                        preferAdaptiveManifests: Boolean,
                        preferManifests: Boolean,
                    ): YouTubePlaybackUrls {
                        calls++
                        assertTrue(preferVideoOnly && allowAdaptiveManifests && preferManifests)
                        return YouTubePlaybackUrls("https://example.invalid/$preferredQuality.mp4", "https://example.invalid/audio.m4a")
                    }
                }
            try {
                YouTubeVideoPrefs.quality = "1080p"
                repo.preloadPlayback(input, extractor)
                assertEquals(1, calls)
                assertEquals("https://www.youtube.com/watch?v=KLMNOPQRSTU", input.uri.toString())
                val resolved = repo.resolvePlayback(input, extractor)
                assertEquals(1, calls)
                assertSame(input.metadata, resolved.metadata)
                assertEquals("https://example.invalid/1080p.mp4", resolved.uri.toString())
                val sibling =
                    input.copy(
                        metadata =
                            input.metadata.copy(
                                approvedSegmentId = "SYNTHETIC_SIBLING",
                                approvedStartMs = 100000,
                                approvedEndMs = 280000,
                            ),
                    )
                assertSame(sibling.metadata, repo.resolvePlayback(sibling, extractor).metadata)
                assertEquals(before, CuratedDatabase.get(context).dao().ledger())
                YouTubeVideoPrefs.quality = "4k"
                assertEquals("https://example.invalid/4k.mp4", repo.resolvePlayback(input, extractor).uri.toString())
                assertEquals(2, calls)
            } finally {
                YouTubeVideoPrefs.quality = originalQuality
                CuratedRepository::class.java
                    .getDeclaredField("preloadedStream")
                    .apply { isAccessible = true }
                    .set(repo, null)
            }
        }

    @Test fun curatedStreamingUsesEstablishedHighQualityPolicyWithoutChangingBounds() =
        runBlocking<Unit> {
            val context = InstrumentationRegistry.getInstrumentation().targetContext
            val originalQuality = YouTubeVideoPrefs.quality
            try {
                YouTubeVideoPrefs.quality = "1080p"
                val input =
                    AerialMedia(
                        uri = "https://www.youtube.com/watch?v=ABCDEFGHIJK".toUri(),
                        source = AerialMediaSource.YOUTUBE,
                        metadata =
                            AerialMediaMetadata(approvedSegmentId = "SYNTHETIC_ONLY", approvedStartMs = 2240, approvedEndMs = 92240),
                    )
                var calls = 0
                val extractor =
                    object : StreamExtractor {
                        override suspend fun extractPlaybackStreams(
                            videoPageUrl: String,
                            preferredQuality: String,
                            preferVideoOnly: Boolean,
                            allowAdaptiveManifests: Boolean,
                            preferAdaptiveManifests: Boolean,
                            preferManifests: Boolean,
                        ): YouTubePlaybackUrls {
                            calls++
                            assertEquals(input.uri.toString(), videoPageUrl)
                            assertEquals("1080p", preferredQuality) // Preserve supersampling on 720p displays.
                            assertTrue(preferVideoOnly)
                            assertTrue(allowAdaptiveManifests)
                            assertTrue(preferManifests)
                            return YouTubePlaybackUrls("https://example.invalid/video.mp4", "https://example.invalid/audio.m4a")
                        }
                    }
                val resolved = CuratedRepository.get(context).resolvePlayback(input, extractor)
                assertEquals(1, calls)
                assertEquals(AerialMediaSource.YOUTUBE, resolved.source)
                assertSame(input.metadata, resolved.metadata)
                assertEquals(2240L, resolved.metadata.approvedStartMs)
                assertEquals(92240L, resolved.metadata.approvedEndMs)
                assertEquals("https://example.invalid/video.mp4", resolved.uri.toString())
                assertEquals("https://example.invalid/audio.m4a", resolved.audioStreamUrl)
            } finally {
                YouTubeVideoPrefs.quality = originalQuality
            }
        }
}
