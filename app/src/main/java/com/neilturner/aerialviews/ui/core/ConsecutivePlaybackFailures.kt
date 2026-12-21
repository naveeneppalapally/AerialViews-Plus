package com.neilturner.aerialviews.ui.core

// Keep independent streaks for decoder errors and watchdog stalls across player replacements.
internal open class ConsecutivePlaybackFailures(
    private val maxConsecutiveFailures: Int,
) {
    private var consecutiveFailures = 0

    fun recordFailure(): Boolean {
        consecutiveFailures += 1
        return consecutiveFailures >= maxConsecutiveFailures
    }

    fun reset() {
        consecutiveFailures = 0
    }

    fun currentCount(): Int = consecutiveFailures
}
