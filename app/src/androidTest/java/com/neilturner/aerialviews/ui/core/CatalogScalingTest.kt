package com.neilturner.aerialviews.ui.core

import androidx.appcompat.view.ContextThemeWrapper
import androidx.core.net.toUri
import androidx.media3.common.C
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.ui.AspectRatioFrameLayout
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.R
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.enums.VideoScale
import com.neilturner.aerialviews.models.prefs.GeneralPrefs
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.models.videos.AerialMediaMetadata
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class CatalogScalingTest {
    @Test fun catalogUsesFitWithoutStretchingWhenFitIsSaved() =
        check(
            VideoScale.SCALE_TO_FIT,
            AspectRatioFrameLayout.RESIZE_MODE_FIT,
            C.VIDEO_SCALING_MODE_SCALE_TO_FIT,
        )

    @Test fun catalogUsesAspectPreservingCropWhenCropIsSaved() =
        check(
            VideoScale.SCALE_TO_FIT_WITH_CROPPING,
            AspectRatioFrameLayout.RESIZE_MODE_ZOOM,
            C.VIDEO_SCALING_MODE_SCALE_TO_FIT_WITH_CROPPING,
        )

    private fun check(
        scale: VideoScale,
        resize: Int,
        decoderScale: Int,
    ) {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        instrumentation.runOnMainSync {
            val original = GeneralPrefs.videoScale
            val context = ContextThemeWrapper(instrumentation.targetContext, R.style.DefaultTheme)
            var view: VideoPlayerView? = null
            try {
                GeneralPrefs.videoScale = scale
                view = VideoPlayerView(context)
                // Test synchronous configuration only. Unknown fixture IDs cannot resolve or publish.
                view.setVideo(
                    AerialMedia(
                        uri = "https://www.youtube.com/watch?v=SYNTHETIC01".toUri(),
                        source = AerialMediaSource.YOUTUBE,
                        metadata =
                            AerialMediaMetadata(
                                approvedSegmentId = "SYNTHETIC_ONLY",
                                approvedStartMs = 1000,
                                approvedEndMs = 181000,
                            ),
                    ),
                )
                assertEquals(resize, view.resizeMode)
                assertEquals(decoderScale, (view.player as ExoPlayer).videoScalingMode)
                assertNotEquals(AspectRatioFrameLayout.RESIZE_MODE_FILL, view.resizeMode)
            } finally {
                view?.release()
                GeneralPrefs.videoScale = original
            }
        }
    }
}
