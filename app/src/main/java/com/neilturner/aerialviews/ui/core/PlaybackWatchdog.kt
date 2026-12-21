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
) {
    private var pending: PlaybackIssue? = null
    private var timer: Job? = null
    private var lastPosition: Long? = null
    private var lastProgressAt = 0L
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
        timer =
            scope.launch {
                var previousFrames = if (next == PlaybackIssue.FROZEN_VIDEO) renderedFrames?.invoke() else null
                var elapsedMs = 0L
                var reported = false
                while (isActive) {
                    if (positionMs != null && stalled(positionMs(), next)) {
                        recovered = true
                        onStalled()
                        return@launch
                    }
                    delay(15_000L)
                    elapsedMs += 15_000L
                    if (reported) continue
                    val due =
                        when (next) {
                            PlaybackIssue.BUFFERING_30S -> {
                                elapsedMs >= 30_000L
                            }

                            PlaybackIssue.FROZEN_VIDEO -> {
                                val current = renderedFrames?.invoke()
                                (current != null && current == previousFrames).also { previousFrames = current }
                            }

                            else -> {
                                true
                            }
                        }
                    if (due) {
                        report(next)
                        reported = true
                        if (positionMs == null) return@launch
                    }
                }
            }
    }

    // Keep the same progress deadline across READY/BUFFERING oscillation. Buffering gets a
    // longer grace so a transient load retry is not mistaken for decoder failure.
    private fun stalled(
        position: Long?,
        mode: PlaybackIssue,
    ): Boolean {
        val buffering = mode == PlaybackIssue.BUFFERING_30S
        if (position == null || position < 0) {
            lastPosition = null
            return false
        }
        val now = nowMs()
        if (position != lastPosition) {
            if (mode == PlaybackIssue.FROZEN_VIDEO) noteForwardProgress(position)
            lastPosition = position
            lastProgressAt = now
            bufferedSinceProgress = buffering
            return false
        }
        bufferedSinceProgress = bufferedSinceProgress || buffering
        return now - lastProgressAt >= if (bufferedSinceProgress) 60_000L else 30_000L
    }

    private fun noteForwardProgress(position: Long) {
        if (!recovered && lastPosition?.let { position > it } == true) onProgress()
    }

    fun reset(finalRenderedPosition: Long? = null) {
        // A healthy short clip may end between two periodic samples.
        if (finalRenderedPosition != null) noteForwardProgress(finalRenderedPosition)
        timer?.cancel()
        timer = null
        pending = null
        lastPosition = null
        recovered = false
    }
}
