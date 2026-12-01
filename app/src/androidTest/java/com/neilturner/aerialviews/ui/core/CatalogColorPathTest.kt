package com.neilturner.aerialviews.ui.core

import androidx.appcompat.view.ContextThemeWrapper
import androidx.core.net.toUri
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.video.MediaCodecVideoRenderer
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.R
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.prefs.GeneralPrefs
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.models.videos.AerialMediaMetadata
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

@RunWith(AndroidJUnit4::class)
class CatalogColorPathTest {
    @Test fun catalogDoesNotActivateGpuColorProcessingWhenVividIsOff() = checkEffects(false)

    @Test fun catalogRetainsExplicitVividPreference() = checkEffects(true)

    private fun checkEffects(vivid: Boolean) {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val context = ContextThemeWrapper(instrumentation.targetContext, R.style.DefaultTheme)
        val original = GeneralPrefs.vividVideo
        lateinit var view: VideoPlayerView
        lateinit var renderer: MediaCodecVideoRenderer
        val barrier = CountDownLatch(1)
        var created = false
        try {
            instrumentation.runOnMainSync {
                GeneralPrefs.vividVideo = vivid
                view = VideoPlayerView(context)
                created = true
                val player = view.player as ExoPlayer
                renderer =
                    (0 until player.rendererCount)
                        .map { player.getRenderer(it) }
                        .filterIsInstance<MediaCodecVideoRenderer>()
                        .single()
                // Unregistered synthetic media cannot be reserved or published. Exercise setVideo's
                // synchronous display configuration before its asynchronous catalog lookup fails.
                view.setVideo(
                    AerialMedia(
                        uri = "https://example.invalid/test.mp4".toUri(),
                        source = AerialMediaSource.CUSTOM,
                        metadata =
                            AerialMediaMetadata(
                                approvedSegmentId = "SYNTHETIC_COLOR_TEST_ONLY",
                                approvedStartMs = 0,
                                approvedEndMs = 180000,
                            ),
                    ),
                )
                player.createMessage { _, _ -> barrier.countDown() }.setType(0).send()
            }
            assertTrue("Renderer message barrier timed out", barrier.await(10, TimeUnit.SECONDS))
            // Regression uses the pinned Media3 renderer's actual state, not a mirrored policy flag.
            val field =
                MediaCodecVideoRenderer::class.java
                    .getDeclaredField("videoEffects")
                    .apply { isAccessible = true }
            val effects = field.get(renderer) as List<*>?
            if (vivid) assertEquals(2, effects?.size) else assertNull(effects)
        } finally {
            instrumentation.runOnMainSync {
                if (created) view.release()
                GeneralPrefs.vividVideo = original
            }
        }
    }
}
