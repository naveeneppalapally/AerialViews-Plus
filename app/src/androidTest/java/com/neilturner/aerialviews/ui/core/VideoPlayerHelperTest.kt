package com.neilturner.aerialviews.ui.core

import androidx.core.net.toUri
import androidx.media3.datasource.DefaultHttpDataSource
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.dash.DashMediaSource
import androidx.media3.exoplayer.source.MediaSource
import androidx.media3.exoplayer.source.MergingMediaSource
import androidx.media3.exoplayer.source.ProgressiveMediaSource
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.models.videos.AerialMediaMetadata
import com.neilturner.aerialviews.providers.curated.YouTubeCatalog
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class VideoPlayerHelperTest {
    @Test fun allBundledReviewedWindowsCanBePrepared() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val context = instrumentation.targetContext
        val manifestBytes = context.assets.open("youtube_catalog/current.json").use { it.readBytes() }
        val manifestEntries = JSONObject(manifestBytes.toString(Charsets.UTF_8)).getInt("entries")
        val catalog =
            YouTubeCatalog.readGeneration(manifestBytes) {
                context.assets.open("youtube_catalog/$it").use { input -> input.readBytes() }
            }
        assertTrue(catalog.segments.isNotEmpty())
        assertEquals(manifestEntries, catalog.segments.size)
        instrumentation.runOnMainSync {
            val player = ExoPlayer.Builder(context).build()
            try {
                catalog.segments.forEach { segment ->
                    val media =
                        AerialMedia(
                            "https://example.invalid/SYNTHETIC.mp4".toUri(),
                            source = AerialMediaSource.YOUTUBE,
                            metadata =
                                AerialMediaMetadata(
                                    approvedSegmentId = segment.segmentId,
                                    approvedStartMs = segment.startMs,
                                    approvedEndMs = segment.endMs,
                                ),
                        )
                    VideoPlayerHelper.setupMediaSource(context, player, media)
                }
            } finally {
                player.release()
            }
        }
    }

    @Test fun invalidOrOverflowingBoundsRemainRejected() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val context = instrumentation.targetContext
        instrumentation.runOnMainSync {
            val player = ExoPlayer.Builder(context).build()
            try {
                listOf(-1L to 90_000L, 100L to 100L, 200L to 100L, 0L to Long.MAX_VALUE).forEach { (start, end) ->
                    val media =
                        AerialMedia(
                            "https://example.invalid/SYNTHETIC.mp4".toUri(),
                            source = AerialMediaSource.YOUTUBE,
                            metadata =
                                AerialMediaMetadata(
                                    approvedSegmentId = "SYNTHETIC_ONLY",
                                    approvedStartMs = start,
                                    approvedEndMs = end,
                                ),
                        )
                    assertThrows(IllegalArgumentException::class.java) {
                        VideoPlayerHelper.setupMediaSource(context, player, media)
                    }
                }
            } finally {
                player.release()
            }
        }
    }

    @Test
    fun youtubeMediaSourceMergesSeparateAudioStreams() {
        val media =
            AerialMedia(
                uri = "https://example.com/video.mp4".toUri(),
                source = AerialMediaSource.YOUTUBE,
                streamUrl = "https://example.com/video.mp4",
                audioStreamUrl = "https://example.com/audio.m4a",
            )

        val mediaSource = buildYouTubeMediaSource(media)

        assertTrue(
            "Expected YouTube media with separate audioStreamUrl to use MergingMediaSource, " +
                "got ${mediaSource.javaClass.name}",
            mediaSource is MergingMediaSource,
        )
    }

    @Test
    fun youtubeMediaSourceKeepsDashWhenNoSeparateAudioExists() {
        val media =
            AerialMedia(
                uri = "https://example.com/manifest/dash/video.mpd".toUri(),
                source = AerialMediaSource.YOUTUBE,
            )

        val mediaSource = buildYouTubeMediaSource(media)

        assertTrue(
            "Expected DASH media without separate audio to stay DASH, got ${mediaSource.javaClass.name}",
            mediaSource is DashMediaSource,
        )
    }

    @Test
    fun youtubeMediaSourceUsesProgressiveForDirectVideoOnlyStream() {
        val media =
            AerialMedia(
                uri = "https://example.com/video.mp4".toUri(),
                source = AerialMediaSource.YOUTUBE,
            )

        val mediaSource = buildYouTubeMediaSource(media)

        assertTrue(
            "Expected direct YouTube media without separate audio to use ProgressiveMediaSource, got ${mediaSource.javaClass.name}",
            mediaSource is ProgressiveMediaSource,
        )
    }

    private fun buildYouTubeMediaSource(media: AerialMedia): MediaSource {
        val method =
            VideoPlayerHelper::class.java.getDeclaredMethod(
                "buildYouTubeMediaSource",
                AerialMedia::class.java,
                DefaultHttpDataSource.Factory::class.java,
            )
        method.isAccessible = true
        return method.invoke(VideoPlayerHelper, media, DefaultHttpDataSource.Factory()) as MediaSource
    }
}
