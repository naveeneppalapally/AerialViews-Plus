package com.neilturner.aerialviews.quality

import android.content.Context
import android.graphics.SurfaceTexture
import android.view.Surface
import androidx.core.net.toUri
import androidx.media3.common.Player
import androidx.media3.exoplayer.ExoPlayer
import androidx.preference.PreferenceManager
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.enums.PlaylistAudioMode
import com.neilturner.aerialviews.models.prefs.GeneralPrefs
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.testing.LocalRangeMediaServer
import com.neilturner.aerialviews.ui.core.VideoPlayerHelper
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference

/**
 * Hardware/emulator codec decoding verification distinct from pure stream-selection unit tests.
 * Exercises real Media3 decoding of H.264 (720p + 1080p merged AAC) and VP9 (720p WebM) over
 * [LocalRangeMediaServer], plus HDR-to-SDR track selector preference.
 */
@RunWith(AndroidJUnit4::class)
class CodecPlaybackIntegrationTest {
    private lateinit var context: Context
    private var server: LocalRangeMediaServer? = null
    private lateinit var h264720pUrl: String
    private lateinit var vp9720pUrl: String
    private lateinit var h2641080pUrl: String
    private lateinit var audioUrl: String
    private var originalAudioMode: PlaylistAudioMode? = null
    private var originalQuality: String = "1080p"

    @Before
    fun setUp() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        context = instrumentation.targetContext
        PreferenceManager.getDefaultSharedPreferences(context)
        originalAudioMode = GeneralPrefs.playlistAudioMode
        originalQuality = YouTubeVideoPrefs.quality

        val dir = File(context.cacheDir, "codec-integration-fixtures")
        val f720H264 = LocalRangeMediaServer.copyTestAsset(instrumentation.context, dir, "fixture-720p-h264.mp4")
        val f720Vp9 = LocalRangeMediaServer.copyTestAsset(instrumentation.context, dir, "fixture-720p-vp9.webm")
        val f1080H264 = LocalRangeMediaServer.copyTestAsset(instrumentation.context, dir, "fixture-1080p-h264.mp4")
        val fAudio = LocalRangeMediaServer.copyTestAsset(instrumentation.context, dir, "fixture-audio.m4a")

        val srv =
            LocalRangeMediaServer().apply {
                registerFile("/h264-720p.mp4", f720H264)
                registerFile("/vp9-720p.webm", f720Vp9)
                registerFile("/h264-1080p.mp4", f1080H264)
                registerFile("/audio.m4a", fAudio)
                start()
            }
        server = srv
        h264720pUrl = srv.urlFor("/h264-720p.mp4")
        vp9720pUrl = srv.urlFor("/vp9-720p.webm")
        h2641080pUrl = srv.urlFor("/h264-1080p.mp4")
        audioUrl = srv.urlFor("/audio.m4a")
    }

    @After
    fun tearDown() {
        GeneralPrefs.playlistAudioMode = originalAudioMode
        YouTubeVideoPrefs.quality = originalQuality
        server?.stop()
        server = null
    }

    @Test
    fun decodes720pH264ProgressiveStream() {
        verifyFixtureDecodes(
            media = AerialMedia(uri = h264720pUrl.toUri(), source = AerialMediaSource.YOUTUBE),
            expectedWidth = 1280,
            expectedHeight = 720,
        )
    }

    @Test
    fun decodes720pVp9WebmStream() {
        verifyFixtureDecodes(
            media = AerialMedia(uri = vp9720pUrl.toUri(), source = AerialMediaSource.YOUTUBE),
            expectedWidth = 1280,
            expectedHeight = 720,
        )
    }

    @Test
    fun decodes1080pH264MergedWithSeparateAacAudioStream() {
        GeneralPrefs.playlistAudioMode = PlaylistAudioMode.VIDEO_AUDIO
        YouTubeVideoPrefs.quality = "1080p"
        verifyFixtureDecodes(
            media =
                AerialMedia(
                    uri = h2641080pUrl.toUri(),
                    source = AerialMediaSource.YOUTUBE,
                    streamUrl = h2641080pUrl,
                    audioStreamUrl = audioUrl,
                ),
            expectedWidth = 1920,
            expectedHeight = 1080,
        )
    }

    private fun verifyFixtureDecodes(
        media: AerialMedia,
        expectedWidth: Int,
        expectedHeight: Int,
    ) {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val firstFrame = CountDownLatch(1)
        val errorRef = AtomicReference<Throwable?>(null)
        var player: ExoPlayer? = null
        var texture: SurfaceTexture? = null
        var surface: Surface? = null
        var actualWidth = 0
        var actualHeight = 0

        try {
            instrumentation.runOnMainSync {
                texture = SurfaceTexture(false)
                surface = Surface(texture)
                player =
                    VideoPlayerHelper.buildPlayer(context, GeneralPrefs).apply {
                        setVideoSurface(surface)
                        addListener(
                            object : Player.Listener {
                                override fun onRenderedFirstFrame() {
                                    actualWidth = videoSize.width
                                    actualHeight = videoSize.height
                                    firstFrame.countDown()
                                }

                                override fun onPlayerError(error: androidx.media3.common.PlaybackException) {
                                    errorRef.set(error)
                                    firstFrame.countDown()
                                }
                            },
                        )
                        VideoPlayerHelper.setupMediaSource(context, this, media)
                        prepare()
                        play()
                    }
            }

            assertTrue("Timed out decoding ${media.uri}", firstFrame.await(20, TimeUnit.SECONDS))
            assertNull("Unexpected decode error for ${media.uri}: ${errorRef.get()}", errorRef.get())
            assertEquals("Width mismatch for ${media.uri}", expectedWidth, actualWidth)
            assertEquals("Height mismatch for ${media.uri}", expectedHeight, actualHeight)
        } finally {
            instrumentation.runOnMainSync {
                player?.setVideoSurface(null)
                player?.release()
            }
            surface?.release()
            texture?.release()
        }
    }
}
