package com.neilturner.aerialviews.ui.core

import com.neilturner.aerialviews.utils.PlaybackIssue
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

// Main thread. Sample decoder counters only during active playback after the first frame.
internal class PlaybackWatchdog(
    private val scope: CoroutineScope,
    private val renderedFrames: (() -> Int?)? = null,
    private val report: (PlaybackIssue) -> Unit = PlaybackIssue::report,
) {
    private var pending: PlaybackIssue? = null
    private var timer: Job? = null

    fun update(
        active: Boolean,
        buffering: Boolean,
        playing: Boolean,
        rendered: Boolean,
    ) {
        val next =
            when {
                !active -> null
                buffering -> PlaybackIssue.BUFFERING_30S
                playing && !rendered -> PlaybackIssue.NO_FIRST_FRAME_15S
                playing && rendered && renderedFrames != null -> PlaybackIssue.FROZEN_VIDEO
                else -> null
            }
        if (pending == next) return
        reset()
        if (next == null) return
        pending = next
        timer =
            scope.launch {
                if (next == PlaybackIssue.FROZEN_VIDEO && renderedFrames != null) {
                    var previous = renderedFrames()
                    while (isActive) {
                        delay(15_000L)
                        val current = renderedFrames()
                        if (current != null && current == previous) {
                            report(next)
                            break
                        }
                        previous = current
                    }
                } else {
                    delay(if (next == PlaybackIssue.BUFFERING_30S) 30_000L else 15_000L)
                    report(next)
                }
            }
    }

    fun reset() {
        timer?.cancel()
        timer = null
        pending = null
    }
}
