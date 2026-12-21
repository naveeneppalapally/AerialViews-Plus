package com.neilturner.aerialviews.ui.core

import android.graphics.SurfaceTexture
import android.view.Surface
import androidx.core.net.toUri
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.exoplayer.ExoPlayer
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.prefs.GeneralPrefs
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.testing.LocalRangeMediaServer
import com.neilturner.aerialviews.testing.ScreenControllerProbe
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.nio.ByteBuffer
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicReference

// Exercise production source construction, Media3's HLS parser, HTTP reads and a real H.264
// decoder. All locations, including playlist child URIs, resolve to one loopback origin.
@RunWith(AndroidJUnit4::class)
class CustomHlsPlaybackTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val context = instrumentation.targetContext
    private val server = LocalRangeMediaServer()
    private lateinit var directory: File
    private lateinit var surface: Surface
    private lateinit var texture: SurfaceTexture
    private lateinit var player: ExoPlayer
    private var oldAudio = false

    @Before
    fun setUp() {
        directory = File(context.cacheDir, "hls-test-${System.nanoTime()}").apply { check(mkdir()) }
        server.start()
        val fixture = LocalRangeMediaServer.copyTestAsset(instrumentation.context, directory, "fixture-dash-video.mp4")
        val data = fixture.readBytes()
        // Split the existing fragmented test MP4 at its first movie fragment. No extra APK asset.
        var offset = 0
        while (offset + 8 <= data.size && String(data, offset + 4, 4, Charsets.US_ASCII) != "moof") {
            val size = ByteBuffer.wrap(data, offset, 4).int
            check(size in 8..(data.size - offset))
            offset += size
        }
        check(offset in 8..(data.size - 8))

        fun register(
            name: String,
            bytes: ByteArray,
        ) {
            val file = File(directory, name).apply { writeBytes(bytes) }
            server.registerFile("/$name", file, "video/mp4")
        }
        register("init.mp4", data.copyOfRange(0, offset))
        register("clip.m4s", data.copyOfRange(offset, data.size))
        server.registerFile("/control.mp4", fixture)
        instrumentation.runOnMainSync {
            oldAudio = GeneralPrefs.alwaysProvideAudioTrack
            GeneralPrefs.alwaysProvideAudioTrack = false
            texture = SurfaceTexture(false)
            surface = Surface(texture)
            player = ExoPlayer.Builder(context).build()
            player.setVideoSurface(surface)
        }
    }

    @After
    fun tearDown() {
        instrumentation.runOnMainSync {
            if (::player.isInitialized) player.release()
            if (::surface.isInitialized) surface.release()
            if (::texture.isInitialized) texture.release()
            GeneralPrefs.alwaysProvideAudioTrack = oldAudio
        }
        server.stop()
        if (::directory.isInitialized) directory.deleteRecursively()
    }

    private fun manifest(
        live: Boolean,
        segment: String = "clip.m4s",
    ) {
        val text =
            buildString {
                appendLine("#EXTM3U")
                appendLine("#EXT-X-VERSION:7")
                appendLine("#EXT-X-TARGETDURATION:4")
                appendLine("#EXT-X-MEDIA-SEQUENCE:0")
                appendLine("#EXT-X-MAP:URI=\"init.mp4\"")
                repeat(if (live) 4 else 1) {
                    if (it > 0) appendLine("#EXT-X-DISCONTINUITY")
                    appendLine("#EXTINF:4.0,")
                    appendLine(segment)
                }
                if (!live) appendLine("#EXT-X-ENDLIST")
            }
        val file = File(directory, "test.m3u8").apply { writeText(text) }
        server.registerFile("/test.m3u8", file, "application/vnd.apple.mpegurl")
    }

    private class Signals : Player.Listener {
        val frameOrError = CountDownLatch(1)
        val endedOrError = CountDownLatch(1)
        val error = AtomicReference<PlaybackException?>()

        override fun onRenderedFirstFrame() = frameOrError.countDown()

        override fun onPlayerError(error: PlaybackException) {
            this.error.set(error)
            frameOrError.countDown()
            endedOrError.countDown()
        }

        override fun onPlaybackStateChanged(playbackState: Int) {
            if (playbackState == Player.STATE_ENDED) endedOrError.countDown()
        }

        fun requireFrame() {
            assertTrue("No decoder frame or failure", frameOrError.await(20, TimeUnit.SECONDS))
            error.get()?.let { throw AssertionError("Media3 playback failed", it) }
        }
    }

    private fun play(media: AerialMedia): Signals {
        val signals = Signals()
        instrumentation.runOnMainSync {
            player.addListener(signals)
            VideoPlayerHelper.setupMediaSource(context, player, media)
            player.prepare()
            player.play()
        }
        return signals
    }

    private fun item(
        path: String,
        source: AerialMediaSource,
    ) = AerialMedia(server.urlFor(path).toUri(), source = source)

    @Test
    fun finitePlaylistFromCustomFeedRendersAndActuallyEnds() {
        manifest(live = false)
        val signals = play(item("/test.m3u8?mode=fixture", AerialMediaSource.CUSTOM))
        signals.requireFrame()
        assertTrue(signals.endedOrError.await(12, TimeUnit.SECONDS))
        signals.error.get()?.let { throw AssertionError(it) }
        assertTrue(server.recordedRequests().any { it.path == "/clip.m4s" })
        instrumentation.runOnMainSync {
            assertEquals(Player.STATE_ENDED, player.playbackState)
            assertTrue("Expected real media progression", player.currentPosition >= 3_500)
        }
    }

    @Test
    fun movingLiveWindowIsNotAFinishBoundaryAndCanSwitchToFinitePlayback() {
        manifest(live = true)
        instrumentation.runOnMainSync { GeneralPrefs.alwaysProvideAudioTrack = true }
        val live = item("/test.m3u8", AerialMediaSource.HLS)
        val liveSignals = play(live)
        liveSignals.requireFrame()
        instrumentation.runOnMainSync {
            assertTrue(player.isCurrentMediaItemLive && player.isCurrentMediaItemDynamic)
            assertTrue("Expected a nonempty live window, not a clip duration", player.duration > 0L)
            assertEquals(0L to 0L, VideoPlayerHelper.calculatePlaybackParameters(player, live, GeneralPrefs))
            player.removeListener(liveSignals)
        }
        // Explicit next/source selection still works; the window itself must not advance the item.
        val control = play(item("/control.mp4", AerialMediaSource.CUSTOM))
        control.requireFrame()
        assertTrue(server.recordedRequests().any { it.path == "/control.mp4" })
    }

    @Test
    fun oldAndDuplicateFinishCallbacksCannotAdvanceTheCurrentClip() {
        // This view is deliberately unattached: it queues its real finish Runnable. Drive that
        // specific callback at controlled times, including after replacement; Media3 itself
        // still loads the real source, renders, advances, and produces the genuine ENDED event.
        val finishes = AtomicInteger()
        lateinit var view: VideoPlayerView
        lateinit var viewPlayer: ExoPlayer
        var created = false

        fun queueClip(): Signals {
            val signals = Signals()
            instrumentation.runOnMainSync {
                viewPlayer.addListener(signals)
                view.setVideo(item("/control.mp4", AerialMediaSource.CUSTOM))
                view.start()
            }
            signals.requireFrame()
            return signals
        }
        val oldLoop = GeneralPrefs.loopUntilSkipped
        val oldMax = GeneralPrefs.maxVideoLength
        val oldRandom = GeneralPrefs.randomStartPosition
        try {
            instrumentation.runOnMainSync {
                GeneralPrefs.loopUntilSkipped = false
                GeneralPrefs.maxVideoLength = "0"
                GeneralPrefs.randomStartPosition = false
                view = VideoPlayerView(context)
                created = true
                view.setOnPlayerListener(
                    object : VideoPlayerView.OnVideoPlayerEventListener {
                        override fun onVideoAlmostFinished() {
                            finishes.incrementAndGet()
                        }

                        override fun onVideoError(isDecoderFailure: Boolean) = Unit

                        override fun onVideoPrepared() = Unit

                        override fun onVideoPlaybackSpeedChanged() = Unit

                        override fun onVideoMetadataExtracted(metadata: ExtractedVideoMetadata) = Unit
                    },
                )
                viewPlayer = view.player as ExoPlayer
                viewPlayer.setVideoSurface(surface)
            }
            val first = queueClip()
            lateinit var previousFinish: Runnable
            instrumentation.runOnMainSync {
                previousFinish = ScreenControllerProbe.getField(view, "almostFinishedRunnable")
                viewPlayer.removeListener(first)
            }
            val second = queueClip()
            instrumentation.runOnMainSync {
                previousFinish.run()
                assertEquals("Callback crossed an item boundary", 0, finishes.get())
                val currentFinish = ScreenControllerProbe.getField<Runnable>(view, "almostFinishedRunnable")
                currentFinish.run()
                currentFinish.run()
                assertEquals("Expected exactly one fade signal", 1, finishes.get())
            }
            assertTrue(second.endedOrError.await(12, TimeUnit.SECONDS))
            second.error.get()?.let { throw AssertionError(it) }
            instrumentation.runOnMainSync { assertEquals("Real ENDED duplicated the fade signal", 1, finishes.get()) }
        } finally {
            instrumentation.runOnMainSync {
                if (created) view.release()
                GeneralPrefs.loopUntilSkipped = oldLoop
                GeneralPrefs.maxVideoLength = oldMax
                GeneralPrefs.randomStartPosition = oldRandom
            }
        }
    }

    @Test
    fun interruptedSegmentRequestCanRetryAndRender() {
        manifest(live = false)
        server.registerBehavior(
            "/clip.m4s",
            LocalRangeMediaServer.RouteBehavior.Sequence(
                listOf(LocalRangeMediaServer.RouteBehavior.HttpError(503, "Unavailable")),
                LocalRangeMediaServer.RouteBehavior.ServeFile(File(directory, "clip.m4s"), "video/mp4"),
            ),
        )
        play(item("/test.m3u8", AerialMediaSource.HLS)).requireFrame()
        assertTrue(server.recordedRequests().count { it.path == "/clip.m4s" } >= 2)
    }

    @Test
    fun missingPlaylistAndMissingSegmentAreErrorsAndPlayerCanRecover() {
        val badManifest = play(item("/unavailable.m3u8", AerialMediaSource.HLS))
        assertTrue(badManifest.endedOrError.await(20, TimeUnit.SECONDS))
        assertNotNull(badManifest.error.get())
        instrumentation.runOnMainSync { player.removeListener(badManifest) }
        manifest(live = false, segment = "absent.m4s")
        val missingSegment = play(item("/test.m3u8", AerialMediaSource.HLS))
        assertTrue(missingSegment.endedOrError.await(20, TimeUnit.SECONDS))
        assertNotNull(missingSegment.error.get())
        assertTrue(server.recordedRequests().any { it.path == "/absent.m4s" })
        instrumentation.runOnMainSync { player.removeListener(missingSegment) }
        manifest(live = false)
        play(item("/test.m3u8", AerialMediaSource.HLS)).requireFrame()
    }
}
