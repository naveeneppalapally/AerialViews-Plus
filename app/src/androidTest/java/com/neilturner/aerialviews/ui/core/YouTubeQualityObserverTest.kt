package com.neilturner.aerialviews.ui.core

import android.graphics.SurfaceTexture
import android.view.Surface
import androidx.annotation.OptIn
import androidx.core.net.toUri
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.analytics.AnalyticsListener
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.testing.LocalRangeMediaServer
import com.neilturner.aerialviews.utils.DiagnosticField
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference

@OptIn(UnstableApi::class)
@RunWith(AndroidJUnit4::class)
class YouTubeQualityObserverTest {
    @Test
    fun renderedSingleRenditionHlsIsFixedAndCannotContaminateNextItem() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val context = instrumentation.targetContext
        val dir = File(context.cacheDir, "quality-hls-${System.nanoTime()}")
        val server = LocalRangeMediaServer().start()
        val ready = CountDownLatch(1)
        val error = AtomicReference<PlaybackException?>()
        var player: ExoPlayer? = null
        var surface: Surface? = null
        var texture: SurfaceTexture? = null
        try {
            for ((name, mime) in listOf("all.m3u8" to "application/vnd.apple.mpegurl", "clip.m4s" to "video/mp4")) {
                val file = LocalRangeMediaServer.copyTestAsset(instrumentation.context, dir, "live5s/$name", name)
                server.registerFile("/$name", file, mime)
            }
            val media = AerialMedia(server.urlFor("/all.m3u8").toUri(), source = AerialMediaSource.YOUTUBE)
            val observer =
                object : YouTubeQualityObserver(context) {
                    override fun onEvents(
                        player: Player,
                        events: AnalyticsListener.Events,
                    ) {
                        super.onEvents(player, events)
                        if (events.contains(AnalyticsListener.EVENT_RENDERED_FIRST_FRAME)) ready.countDown()
                    }
                }
            instrumentation.runOnMainSync {
                val p = ExoPlayer.Builder(context).build()
                player = p
                texture = SurfaceTexture(false)
                surface = Surface(texture)
                p.setVideoSurface(surface)
                p.addAnalyticsListener(observer)
                p.addListener(
                    object : Player.Listener {
                        override fun onPlayerError(playbackException: PlaybackException) {
                            error.set(playbackException)
                            ready.countDown()
                        }
                    },
                )
                VideoPlayerHelper.setupMediaSource(context, p, media)
                observer.begin(media, "auto", 2160, p)
                p.prepare()
                p.play()
            }
            assertTrue("No rendered frame or terminal error", ready.await(20, TimeUnit.SECONDS))
            error.get()?.let { throw AssertionError("Local HLS did not render", it) }
            assertTrue(server.recordedRequests().any { it.path == "/clip.m4s" })
            instrumentation.runOnMainSync {
                val p = requireNotNull(player)
                val values = observer.fields().toMap().mapValues { it.value.name }
                assertEquals("AUTO", values[DiagnosticField.QUALITY_REQUEST])
                assertEquals("HLS", values[DiagnosticField.STREAM_TYPE])
                assertEquals("BELOW_720", values[DiagnosticField.INPUT_HEIGHT]) // Real fixture is 96x64.
                assertEquals("FIXED", values[DiagnosticField.SELECTION_MODE])
                assertFalse(values[DiagnosticField.STARTUP_DURATION].isNullOrEmpty())
                assertFalse(values[DiagnosticField.STARTUP_DURATION] == "UNKNOWN")
                // Same player and same URL, new non-YouTube source: old observations must be gone.
                val next = media.copy(source = AerialMediaSource.CUSTOM)
                VideoPlayerHelper.setupMediaSource(context, p, next)
                observer.begin(next, "auto", 2160, p)
                assertTrue(observer.fields().isEmpty())
            }
        } finally {
            instrumentation.runOnMainSync {
                player?.release()
                surface?.release()
                texture?.release()
            }
            server.stop()
            dir.deleteRecursively()
        }
    }
}
