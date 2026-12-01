package com.neilturner.aerialviews.ui.core

import android.content.Context
import android.graphics.SurfaceTexture
import android.view.Surface
import androidx.core.net.toUri
import androidx.media3.common.Player
import androidx.media3.exoplayer.DefaultRenderersFactory
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.audio.AudioSink
import androidx.media3.exoplayer.audio.ForwardingAudioSink
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.models.videos.AerialMediaMetadata
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.nio.ByteBuffer
import java.util.Collections
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

// Synthetic decoder/sink timestamps. This does not certify display pixels,
// audible tail samples, fades, HDR or remote buffering on production TVs.
@RunWith(AndroidJUnit4::class)
class ApprovedBoundsPlaybackTest {
    @Test fun clipBoundsSurviveNonKeyframeStartSeekingAndSpeed() = exerciseClip(180_000L)

    @Test fun admittedShortLegacyWindowRendersAndKeepsAudioVideoBounds() = exerciseClip(90_000L)

    private fun exerciseClip(durationMs: Long) {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val context = instrumentation.targetContext
        val fixture = File(context.cacheDir, "SYNTHETIC-boundary-test.mp4")
        instrumentation.context.assets.open("curation-boundary-fixture.mp4").use { input ->
            fixture.outputStream().use { input.copyTo(it) }
        }
        val frames = Collections.synchronizedList(mutableListOf<Long>())
        val audio = Collections.synchronizedList(mutableListOf<Long>())
        val first = CountDownLatch(1)
        val ended = CountDownLatch(1)
        var failure: Throwable? = null
        var playerCreated = false
        var surfaceCreated = false
        var textureCreated = false
        lateinit var player: ExoPlayer
        lateinit var surface: Surface
        lateinit var texture: SurfaceTexture
        try {
            instrumentation.runOnMainSync {
                val renderers =
                    object : DefaultRenderersFactory(context) {
                        override fun buildAudioSink(
                            context: Context,
                            enableFloatOutput: Boolean,
                            enableAudioOutputPlaybackParameters: Boolean,
                        ): AudioSink {
                            return object : ForwardingAudioSink(
                                requireNotNull(super.buildAudioSink(context, enableFloatOutput, enableAudioOutputPlaybackParameters)),
                            ) {
                                private var streamOffsetUs = 0L

                                override fun setOutputStreamOffsetUs(outputStreamOffsetUs: Long) {
                                    streamOffsetUs = outputStreamOffsetUs
                                    super.setOutputStreamOffsetUs(outputStreamOffsetUs)
                                }

                                override fun handleBuffer(
                                    buffer: ByteBuffer,
                                    presentationTimeUs: Long,
                                    encodedAccessUnitCount: Int,
                                ): Boolean {
                                    if (buffer.hasRemaining()) audio.add(presentationTimeUs - streamOffsetUs)
                                    return super.handleBuffer(buffer, presentationTimeUs, encodedAccessUnitCount)
                                }
                            }
                        }
                    }
                player = ExoPlayer.Builder(context, renderers).build()
                playerCreated = true
                texture = SurfaceTexture(false)
                textureCreated = true
                surface = Surface(texture)
                surfaceCreated = true
                player.setVideoSurface(surface)
                player.setVideoFrameMetadataListener { pts, _, _, _ ->
                    frames.add(pts)
                    first.countDown()
                }
                player.addListener(
                    object : Player.Listener {
                        override fun onPlayerError(error: androidx.media3.common.PlaybackException) {
                            failure = error
                            ended.countDown()
                            first.countDown()
                        }

                        override fun onPlaybackStateChanged(state: Int) {
                            if (state == Player.STATE_ENDED) ended.countDown()
                        }
                    },
                )
                val media =
                    AerialMedia(
                        uri = fixture.toUri(),
                        source = AerialMediaSource.CUSTOM,
                        metadata =
                            AerialMediaMetadata(
                                approvedSegmentId = "SYNTHETIC_TEST_ONLY",
                                approvedStartMs = 2240,
                                approvedEndMs =
                                    2240 + durationMs,
                            ),
                    )
                VideoPlayerHelper.setupMediaSource(context, player, media)
                player.prepare()
                player.play()
            }
            assertTrue("No rendered fixture frame", first.await(30, TimeUnit.SECONDS))
            failure?.let { throw AssertionError("Fixture playback failed", it) }
            instrumentation.runOnMainSync {
                assertEquals(durationMs, player.duration)
                player.setPlaybackSpeed(2f)
                player.seekTo(durationMs - 1000)
            }
            assertTrue("Clip did not end", ended.await(30, TimeUnit.SECONDS))
            failure?.let { throw AssertionError("Fixture playback failed", it) }
            val videoSnapshot = synchronized(frames) { frames.toList() }
            val audioSnapshot = synchronized(audio) { audio.toList() }
            assertTrue("No decoded video", videoSnapshot.isNotEmpty())
            assertTrue(
                "Video renderer leaked outside source interval: $videoSnapshot",
                videoSnapshot.all {
                    it >= 2240000L &&
                        it < (2240 + durationMs) * 1000
                },
            )
            assertTrue("Seek never reached last second", videoSnapshot.any { it >= (2240 + durationMs - 1000) * 1000 })
            assertTrue("No decoded audio", audioSnapshot.isNotEmpty())
            assertTrue(
                "Audio buffer starts leaked: ${audioSnapshot.take(8)}",
                audioSnapshot.all {
                    it >= 2240000L &&
                        it < (2240 + durationMs) * 1000
                },
            )
            instrumentation.runOnMainSync {
                player.seekTo(999000) // Seeking beyond the clip cannot enter later source footage.
                assertTrue(player.currentPosition <= durationMs)
            }
        } finally {
            instrumentation.runOnMainSync { if (playerCreated) player.release() }
            if (surfaceCreated) surface.release()
            if (textureCreated) texture.release()
            fixture.delete()
        }
    }
}
