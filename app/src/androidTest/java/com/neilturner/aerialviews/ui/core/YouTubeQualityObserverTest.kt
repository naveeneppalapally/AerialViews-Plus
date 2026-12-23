package com.neilturner.aerialviews.ui.core

import android.graphics.SurfaceTexture
import android.view.Surface
import androidx.annotation.OptIn
import androidx.core.net.toUri
import androidx.media3.common.MediaItem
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
import com.neilturner.aerialviews.utils.PlaybackIssue
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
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
        var music: ExoPlayer? = null
        var capture = PlaybackIssue.recordForTest { }
        val sharedMusicSample = CountDownLatch(1)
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
                    // Regression witness only: the video listener receives the default shared
                    // meter sample even though only the independent music player loaded these bytes.
                    override fun onBandwidthEstimate(
                        eventTime: AnalyticsListener.EventTime,
                        totalLoadTimeMs: Int,
                        totalBytesLoaded: Long,
                        bitrateEstimate: Long,
                    ) {
                        super.onBandwidthEstimate(eventTime, totalLoadTimeMs, totalBytesLoaded, bitrateEstimate)
                        if (totalLoadTimeMs >= 100 && totalBytesLoaded >= 65_536 && currentEvent(eventTime)) sharedMusicSample.countDown()
                    }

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
            // All video fixture segments together are < 44 KiB; only this parallel audio
            // transfer can trigger the substantive shared sample. Use a real, playable WAV.
            val audio = File(dir, "music.wav")
            val size = 256_000
            val wav = ByteBuffer.allocate(44 + size).order(ByteOrder.LITTLE_ENDIAN)
            wav
                .put("RIFF".toByteArray())
                .putInt(36 + size)
                .put("WAVEfmt ".toByteArray())
                .putInt(16)
                .putShort(1)
                .putShort(1)
                .putInt(16000)
                .putInt(32000)
                .putShort(2)
                .putShort(16)
                .put("data".toByteArray())
                .putInt(size)
            audio.writeBytes(wav.array())
            server.registerFile("/music.wav", audio, "audio/wav", perChunkDelayMs = 35)
            instrumentation.runOnMainSync {
                val other = VideoPlayerHelper.buildAudioPlayer(context)
                music = other
                other.setMediaItem(MediaItem.fromUri(server.urlFor("/music.wav")))
                other.volume = 0f
                other.prepare()
                other.play()
            }
            assertTrue("Music load did not produce a substantive shared callback", sharedMusicSample.await(20, TimeUnit.SECONDS))
            assertTrue(server.recordedRequests().any { it.path == "/music.wav" })
            instrumentation.runOnMainSync {
                val p = requireNotNull(player)
                val values = observer.fields().toMap().mapValues { it.value.name }
                assertEquals("UNKNOWN", values[DiagnosticField.BANDWIDTH])
                assertEquals("UNKNOWN", values[DiagnosticField.NETWORK_EVIDENCE])
                assertEquals("AUTO", values[DiagnosticField.QUALITY_REQUEST])
                assertEquals("HLS", values[DiagnosticField.STREAM_TYPE])
                assertEquals("BELOW_720", values[DiagnosticField.INPUT_HEIGHT]) // Real fixture is 96x64.
                assertEquals("FIXED", values[DiagnosticField.SELECTION_MODE])
                assertFalse(values[DiagnosticField.STARTUP_DURATION].isNullOrEmpty())
                assertFalse(values[DiagnosticField.STARTUP_DURATION] == "UNKNOWN")
                capture.close()
                capture = PlaybackIssue.recordForTest { }
                assertTrue("An old item must not export pre-consent quality or rebuffer history", observer.fields().isEmpty())
                // Same player and same URL, new non-YouTube source: old observations must be gone.
                val next = media.copy(source = AerialMediaSource.CUSTOM)
                VideoPlayerHelper.setupMediaSource(context, p, next)
                observer.begin(next, "auto", 2160, p)
                assertTrue(observer.fields().isEmpty())
            }
        } finally {
            instrumentation.runOnMainSync {
                music?.release()
                player?.release()
                surface?.release()
                texture?.release()
            }
            capture.close()
            server.stop()
            dir.deleteRecursively()
        }
    }
}
