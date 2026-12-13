package com.neilturner.aerialviews.ui.core

import kotlin.math.roundToInt

/**
 * Pure recovery, backoff, and OLED burn-in mitigation rules for YouTube outages
 * and source recovery during screensaver playback.
 */
internal object YouTubeRecoveryPolicy {
    const val MIN_RECOVERY_DELAY_MS = 30_000L
    const val MAX_TRANSIENT_RECOVERY_DELAY_MS = 300_000L
    const val BURN_IN_SHIFT_INTERVAL_MS = 45_000L
    const val MIXED_RECOVERY_REFRESH_COOLDOWN_MS = 60_000L
    const val UNAVAILABLE_TEXT_ALPHA = 0.70f

    @Volatile
    private var retryDelayOverrideMsForTest: Long? = null

    internal fun setRetryDelayOverrideForTest(delayMs: Long?) {
        retryDelayOverrideMsForTest = delayMs
    }

    private val BURN_IN_OFFSETS_DP =
        listOf(
            0f to 0f,
            -16f to -10f,
            16f to -10f,
            16f to 10f,
            -16f to 10f,
        )

    /**
     * Computes the conservative delay before automatically retrying YouTube-only playback.
     * Respects any active [throttlingCooldownRemainingMs] so circuit-breaker cooldowns are
     * never bypassed or hammered, and otherwise applies bounded exponential backoff.
     */
    fun nextRetryDelayMs(
        attempt: Int,
        throttlingCooldownRemainingMs: Long,
    ): Long {
        retryDelayOverrideMsForTest?.let { return it.coerceAtLeast(100L) }
        if (throttlingCooldownRemainingMs > 0L) {
            return maxOf(throttlingCooldownRemainingMs, MIN_RECOVERY_DELAY_MS)
        }
        val shift = attempt.coerceIn(0, 4)
        return (MIN_RECOVERY_DELAY_MS * (1L shl shift)).coerceAtMost(MAX_TRANSIENT_RECOVERY_DELAY_MS)
    }

    /**
     * Gentle pixel shift in pixels for static temporary unavailable notices so OLED TVs
     * do not retain high-contrast static text in one position.
     */
    fun burnInShiftPx(
        tick: Int,
        density: Float,
    ): Pair<Float, Float> {
        val safeDensity = density.takeIf { it > 0f } ?: 1f
        val (dxDp, dyDp) = BURN_IN_OFFSETS_DP[tick.mod(BURN_IN_OFFSETS_DP.size)]
        return (dxDp * safeDensity).roundToInt().toFloat() to (dyDp * safeDensity).roundToInt().toFloat()
    }

    /**
     * Returns true when a mixed-source session (with YouTube enabled) previously filtered
     * YouTube out during a cooldown and should rebuild the playlist now that cooldown ended.
     */
    fun shouldRefreshPlaylistOnYouTubeRecovery(
        youtubeEnabled: Boolean,
        youtubeCurrentlyUnavailable: Boolean,
        playlistHasYouTube: Boolean,
        lastRefreshAttemptElapsedMs: Long,
        nowElapsedMs: Long,
        minRefreshIntervalMs: Long = MIXED_RECOVERY_REFRESH_COOLDOWN_MS,
    ): Boolean {
        if (!youtubeEnabled || youtubeCurrentlyUnavailable || playlistHasYouTube) {
            return false
        }
        if (lastRefreshAttemptElapsedMs <= 0L) {
            return true
        }
        return (nowElapsedMs - lastRefreshAttemptElapsedMs) >= minRefreshIntervalMs
    }
}
