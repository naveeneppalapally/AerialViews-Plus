package com.neilturner.aerialviews.ui.core

import android.graphics.SurfaceTexture
import android.view.Surface
import androidx.media3.common.Player
import androidx.media3.exoplayer.ExoPlayer
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.providers.curated.CuratedDatabase
import com.neilturner.aerialviews.providers.curated.CuratedRepository
import com.neilturner.aerialviews.providers.youtube.NewPipeHelper
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

// Opt-in network experiment, not an approval or a standard offline regression.
@RunWith(AndroidJUnit4::class)
class YouTubeStreamingSmokeTest {
    @Test fun liveCatalogClipRendersViaNewPipe() =
        runBlocking<Unit> {
            assumeTrue(InstrumentationRegistry.getArguments().getString("liveYouTube") == "true")
            val instrumentation = InstrumentationRegistry.getInstrumentation()
            val context = instrumentation.targetContext
            CuratedDatabase.get(context).clearAllTables()
            NewPipeHelper.init()
            YouTubeVideoPrefs.quality = "1080p"
            val repository = CuratedRepository.get(context)
            val media =
                repository.playlist().first {
                    it.source == AerialMediaSource.YOUTUBE &&
                        it.metadata.approvedEndMs - it.metadata.approvedStartMs >= 180000
                }
            val resolved = withTimeout(90000) { repository.resolvePlayback(media) }
            assertFalse("A watch page cannot be sent to the media parser", resolved.uri.toString().contains("youtube.com/watch"))
            assertEquals(media.metadata.exif.description, resolved.metadata.exif.description)
            val first = CountDownLatch(1)
            val ended = CountDownLatch(1)
            val frames = java.util.Collections.synchronizedList(mutableListOf<Long>())
            var failure: Throwable? = null
            var player: ExoPlayer? = null
            var texture: SurfaceTexture? = null
            var surface: Surface? = null
            try {
                instrumentation.runOnMainSync {
                    texture = SurfaceTexture(false)
                    surface = Surface(texture)
                    player =
                        ExoPlayer.Builder(context).build().also { p ->
                            p.setVideoSurface(surface)
                            p.setVideoFrameMetadataListener { pts, _, _, _ ->
                                frames.add(pts)
                                first.countDown()
                            }
                            p.addListener(
                                object : Player.Listener {
                                    override fun onPlayerError(error: androidx.media3.common.PlaybackException) {
                                        failure = error
                                        first.countDown()
                                        ended.countDown()
                                    }

                                    override fun onPlaybackStateChanged(state: Int) {
                                        if (state == Player.STATE_ENDED) ended.countDown()
                                    }
                                },
                            )
                            VideoPlayerHelper.setupMediaSource(context, p, resolved)
                            p.prepare()
                            p.play()
                        }
                }
                assertTrue("Public YouTube stream did not render", first.await(60, TimeUnit.SECONDS))
                failure?.let { throw AssertionError("Live YouTube extraction/playback failed", it) }
                assertTrue(frames.isNotEmpty())
                assertTrue(frames.all { it >= media.metadata.approvedStartMs * 1000 && it < media.metadata.approvedEndMs * 1000 })
                var duration = 0L
                instrumentation.runOnMainSync {
                    duration = requireNotNull(player).duration
                    requireNotNull(player).seekTo((duration - 1000).coerceAtLeast(0))
                }
                assertTrue("Public stream did not end after seeking to the last second", ended.await(45, TimeUnit.SECONDS))
                failure?.let { throw AssertionError("Live YouTube seek failed", it) }
                assertTrue(frames.any { it >= (media.metadata.approvedStartMs + duration - 1500) * 1000 })
                assertTrue(frames.all { it >= media.metadata.approvedStartMs * 1000 && it < media.metadata.approvedEndMs * 1000 })
                instrumentation.runOnMainSync {
                    val p = requireNotNull(player)
                    // Legacy metadata may round duration to whole seconds; Media3
                    // ends at the actual transport duration if shorter than the bound.
                    assertTrue(p.duration > 0 && p.duration <= media.metadata.approvedEndMs - media.metadata.approvedStartMs)
                    instrumentation.sendStatus(
                        0,
                        android.os.Bundle().apply {
                            putString("live_video_id", media.metadata.exif.description)
                            putLong("catalog_start_ms", media.metadata.approvedStartMs)
                            putLong("catalog_end_ms", media.metadata.approvedEndMs)
                            putLong("clipped_duration_ms", p.duration)
                            putInt("rendered_width", p.videoSize.width)
                            putInt("rendered_height", p.videoSize.height)
                            putLong("first_render_pts_us", frames.first())
                            putLong("last_render_pts_us", frames.last())
                        },
                    )
                }
            } finally {
                instrumentation.runOnMainSync { player?.release() }
                surface?.release()
                texture?.release()
                CuratedDatabase.get(context).clearAllTables()
            }
        }
}
