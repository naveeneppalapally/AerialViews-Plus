package com.neilturner.aerialviews.ui.core

import com.neilturner.aerialviews.utils.PlaybackIssue
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

// Main thread. Diagnostics and recovery share a single sampling job.
internal class PlaybackWatchdog(
    private val scope: CoroutineScope,
    private val renderedFrames: (() -> Int?)? = null,
    private val report: (PlaybackIssue) -> Unit = PlaybackIssue::report,
    private val positionMs: (() -> Long?)? = null,
    private val nowMs: () -> Long = { System.nanoTime() / 1_000_000L },
    private val onStalled: () -> Unit = {},
    private val onProgress: () -> Unit = {},
    private val isDynamicLive: () -> Boolean = { false },
    private val livePeriodPositionMs: () -> Long? = { null },
    private val onRenderProgress: () -> Unit = {},
    // ENDED makes isPlaying false before teardown, but Media3 may still expose the final counter.
    private val terminalRenderedFrames: (() -> Int?)? = renderedFrames,
) {
    private var pending: PlaybackIssue? = null
    private var timer: Job? = null
    private var lastPosition: Long? = null
    private var lastProgressAt: Long? = null
    private var sampledLive = false
    private var sampledFrames: Int? = null
    private var bufferedSinceProgress = false
    private var recovered = false

    fun update(
        active: Boolean,
        buffering: Boolean,
        playing: Boolean,
        rendered: Boolean,
        finalRenderedPosition: Long? = null,
    ) {
        val next =
            when {
                !active -> null
                buffering -> PlaybackIssue.BUFFERING_30S
                playing && !rendered -> PlaybackIssue.NO_FIRST_FRAME_15S
                playing && rendered && (renderedFrames != null || positionMs != null) -> PlaybackIssue.FROZEN_VIDEO
                else -> null
            }
        if (next == null) {
            reset(finalRenderedPosition)
            return
        }
        if (pending == next || recovered) return
        timer?.cancel()
        pending = next
        sampledFrames = null
        timer =
            scope.launch {
                var elapsedMs = 0L
                var reported = false
                while (isActive) {
                    val previousFrames = sampledFrames
                    val frames = if (next == PlaybackIssue.FROZEN_VIDEO) renderedFrames?.invoke() else null
                    sampledFrames = frames
                    if (!reported && elapsedMs > 0L) {
                        val due =
                            when (next) {
                                PlaybackIssue.BUFFERING_30S -> elapsedMs >= 30_000L
                                PlaybackIssue.FROZEN_VIDEO -> frames != null && frames == previousFrames && (frames > 0 || !isDynamicLive())
                                else -> true
                            }
                        if (due) {
                            report(next)
                            reported = true
                            if (positionMs == null) return@launch
                        }
                    }
                    if (positionMs != null && stalled(positionMs(), next, frames, previousFrames)) {
                        recovered = true
                        onStalled()
                        return@launch
                    }
                    delay(15_000L)
                    elapsedMs += 15_000L
                }
            }
    }

    // Keep the same progress deadline across READY/BUFFERING oscillation. Buffering gets a
    // longer grace so a transient load retry is not mistaken for decoder failure.
    private fun stalled(
        windowPosition: Long?,
        mode: PlaybackIssue,
        frames: Int?,
        previousFrames: Int?,
    ): Boolean {
        val live = isDynamicLive()
        val buffering = mode == PlaybackIssue.BUFFERING_30S
        // A moving DVR window can repeatedly put a playing decoder at the very same
        // relative position, or rebase that position while the decoder is frozen.
        val position = if (live) livePeriodPositionMs()?.takeIf { it >= 0 } else windowPosition
        if (windowPosition == null || windowPosition < 0 ||
            (live && mode == PlaybackIssue.FROZEN_VIDEO && position == null && (frames == null || frames <= 0))
        ) {
            lastPosition = null
            lastProgressAt = null
            return false
        }
        val previous = lastPosition.takeIf { live == sampledLive }
        val since = lastProgressAt.takeIf { live == sampledLive }
        val playheadAdvanced = advanced(previous, position, live)
        val progressed =
            if (live) {
                mode == PlaybackIssue.FROZEN_VIDEO && liveAdvanced(previousFrames, frames, playheadAdvanced)
            } else {
                playheadAdvanced
            }
        sampledLive = live
        lastPosition = if (live && previous != null && position != null && !playheadAdvanced) previous else position
        val now = nowMs()
        if (since == null || progressed || (!live && position != previous)) {
            if (since != null && mode == PlaybackIssue.FROZEN_VIDEO && progressed) {
                onProgress() // Unchanged operational retry-budget behavior.
                if (consistentVideoOutput(previousFrames, frames)) onRenderProgress()
            }
            lastProgressAt = now
            bufferedSinceProgress = buffering
            return false
        }
        bufferedSinceProgress = bufferedSinceProgress || buffering
        return now - since >= if (bufferedSinceProgress) 60_000L else 30_000L
    }

    // A ticking audio/media clock can't prove that an established video renderer is
    // still delivering output. For renderers without usable counters, use media time.
    private fun liveAdvanced(
        previousFrames: Int?,
        frames: Int?,
        playheadAdvanced: Boolean,
    ): Boolean =
        if (previousFrames != null && frames != null && frames > 0 && frames >= previousFrames) {
            frames > previousFrames
        } else {
            // Missing counters, tunneling, or the first sample after a decoder change.
            playheadAdvanced
        }

    // A moving audio clock with a stationary observed video counter cannot prove video recovery.
    // Tunneling may provide no counter; then render + verified playhead movement is the best evidence.
    private fun consistentVideoOutput(
        before: Int?,
        after: Int?,
    ): Boolean = (before == null && after == null) || (before != null && after != null && after > before)

    // Period and window times are rounded independently to milliseconds.
    private fun advanced(
        previous: Long?,
        current: Long?,
        live: Boolean,
    ): Boolean = previous != null && current != null && current - previous > (if (live) 1L else 0L)

    fun reset(finalRenderedPosition: Long? = null) {
        // A healthy short clip may end between samples. Never compare a final raw
        // DVR offset with a sampled period position or credit a seek as progress.
        if (finalRenderedPosition != null && lastProgressAt != null && !recovered && sampledLive == isDynamicLive()) {
            val end = if (sampledLive) livePeriodPositionMs() else finalRenderedPosition
            val moved = advanced(lastPosition, end, sampledLive)
            val frames = renderedFrames?.invoke()
            val finalProgress =
                if (sampledLive) {
                    // Playback stopping can itself make the decoder counters disappear.
                    val last = sampledFrames
                    if (last != null && last > 0) frames != null && frames > last else moved
                } else {
                    moved
                }
            if (finalProgress) {
                onProgress()
                if (pending == PlaybackIssue.FROZEN_VIDEO &&
                    consistentVideoOutput(sampledFrames, frames ?: terminalRenderedFrames?.invoke())
                ) {
                    onRenderProgress()
                }
            }
        }
        timer?.cancel()
        timer = null
        pending = null
        lastPosition = null
        lastProgressAt = null
        sampledFrames = null
        recovered = false
    }
}
