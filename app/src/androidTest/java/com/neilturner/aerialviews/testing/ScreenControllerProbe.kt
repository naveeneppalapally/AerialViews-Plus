package com.neilturner.aerialviews.testing

import android.os.SystemClock
import androidx.annotation.OptIn
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.ExoPlayer
import androidx.test.core.app.ActivityScenario
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.ui.core.ScreenController
import com.neilturner.aerialviews.ui.core.VideoPlayerView
import com.neilturner.aerialviews.ui.core.VideoState
import com.neilturner.aerialviews.ui.screensaver.TestActivity

/**
 * Reads live playback state from [TestActivity] / [ScreenController] / [VideoPlayerView]
 * on the main thread so instrumentation tests verify real frame rendering, advancing
 * positions, and clean player teardown rather than metadata changes alone.
 */
object ScreenControllerProbe {
    data class Snapshot(
        val controllerPresent: Boolean = false,
        val isStopped: Boolean = false,
        val canSkip: Boolean = false,
        val isPaused: Boolean = false,
        val videoId: String = "",
        val approvedSegmentId: String = "",
        val uri: String = "",
        val playbackState: Int = Player.STATE_IDLE,
        val isPlaying: Boolean = false,
        val playWhenReady: Boolean = false,
        val currentPositionMs: Long = 0L,
        val durationMs: Long = 0L,
        val videoWidth: Int = 0,
        val videoHeight: Int = 0,
        val renderedFrames: Int = 0,
        val videoRenderedFlag: Boolean = false,
        val playerDestroyed: Boolean = false,
        val hasActivePlayer: Boolean = false,
        val loadingVisible: Boolean = false,
        val loadingText: String = "",
        val loadingTextAlpha: Float = 1f,
    ) {
        val isRenderingVideo: Boolean
            get() =
                playbackState == Player.STATE_READY &&
                    isPlaying &&
                    videoRenderedFlag &&
                    (renderedFrames > 0 || (videoWidth > 0 && videoHeight > 0))
    }

    @OptIn(UnstableApi::class)
    fun capture(scenario: ActivityScenario<TestActivity>): Snapshot {
        var result = Snapshot()
        scenario.onActivity { activity ->
            val controller = runCatching { getField<ScreenController?>(activity, "screenController") }.getOrNull()
            if (controller == null) {
                result = Snapshot()
                return@onActivity
            }
            val isStopped = runCatching { getField<Boolean>(controller, "isStopped") }.getOrDefault(false)
            val canSkip = runCatching { getField<Boolean>(controller, "canSkip") }.getOrDefault(false)
            val isPaused = runCatching { getField<Boolean>(controller, "isPaused") }.getOrDefault(false)
            val currentMedia = runCatching { getField<AerialMedia?>(controller, "currentMedia") }.getOrNull()
            val videoPlayer = runCatching { getField<VideoPlayerView?>(controller, "videoPlayer") }.getOrNull()
            val loadingView = runCatching { getField<android.view.View?>(controller, "loadingView") }.getOrNull()
            val loadingTextView = runCatching { getField<android.widget.TextView?>(controller, "loadingText") }.getOrNull()

            val player = videoPlayer?.player as? ExoPlayer
            val videoState = videoPlayer?.let { runCatching { getField<VideoState>(it, "state") }.getOrNull() }
            val playerDestroyed = videoPlayer?.let { runCatching { getField<Boolean>(it, "isDestroyed") }.getOrDefault(false) } ?: false
            val counters = player?.videoDecoderCounters
            counters?.ensureUpdated()

            result =
                Snapshot(
                    controllerPresent = true,
                    isStopped = isStopped,
                    canSkip = canSkip,
                    isPaused = isPaused,
                    videoId =
                        currentMedia
                            ?.metadata
                            ?.exif
                            ?.description
                            .orEmpty(),
                    approvedSegmentId = currentMedia?.metadata?.approvedSegmentId.orEmpty(),
                    uri = currentMedia?.uri?.toString().orEmpty(),
                    playbackState = player?.playbackState ?: Player.STATE_IDLE,
                    isPlaying = player?.isPlaying == true,
                    playWhenReady = player?.playWhenReady == true,
                    currentPositionMs = player?.currentPosition ?: 0L,
                    durationMs = player?.duration ?: 0L,
                    videoWidth = player?.videoSize?.width ?: 0,
                    videoHeight = player?.videoSize?.height ?: 0,
                    renderedFrames = counters?.renderedOutputBufferCount ?: 0,
                    videoRenderedFlag = videoState?.rendered == true,
                    playerDestroyed = playerDestroyed,
                    hasActivePlayer = player != null,
                    loadingVisible = loadingView?.visibility == android.view.View.VISIBLE && (loadingView.alpha > 0.05f),
                    loadingText = loadingTextView?.text?.toString().orEmpty(),
                    loadingTextAlpha = loadingTextView?.alpha ?: 1f,
                )
        }
        return result
    }

    fun waitFor(
        scenario: ActivityScenario<TestActivity>,
        timeoutMs: Long = 20_000L,
        pollIntervalMs: Long = 100L,
        description: String = "screensaver condition",
        predicate: (Snapshot) -> Boolean,
    ): Snapshot {
        val deadline = SystemClock.elapsedRealtime() + timeoutMs
        var last = Snapshot()
        while (SystemClock.elapsedRealtime() < deadline) {
            last = capture(scenario)
            if (predicate(last)) {
                return last
            }
            SystemClock.sleep(pollIntervalMs)
        }
        throw AssertionError("Timed out after ${timeoutMs}ms waiting for $description. Last snapshot=$last")
    }

    fun controller(scenario: ActivityScenario<TestActivity>): ScreenController {
        var controller: ScreenController? = null
        scenario.onActivity { activity ->
            controller = runCatching { getField<ScreenController?>(activity, "screenController") }.getOrNull()
        }
        return requireNotNull(controller) { "ScreenController not initialized on TestActivity" }
    }

    @Suppress("UNCHECKED_CAST")
    fun <T> getField(
        instance: Any,
        fieldName: String,
    ): T {
        var currentClass: Class<*>? = instance.javaClass
        while (currentClass != null) {
            val field = runCatching { currentClass.getDeclaredField(fieldName) }.getOrNull()
            if (field != null) {
                field.isAccessible = true
                return field.get(instance) as T
            }
            currentClass = currentClass.superclass
        }
        error("Unable to find field $fieldName on ${instance.javaClass.name}")
    }
}
