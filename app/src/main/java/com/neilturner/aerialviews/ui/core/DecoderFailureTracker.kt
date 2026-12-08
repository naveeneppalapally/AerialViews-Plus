package com.neilturner.aerialviews.ui.core

import androidx.media3.common.PlaybackException

/**
 * Tracks consecutive hardware video decoder initialization/runtime failures so the player can
 * surface a clear message instead of spinning indefinitely or invalidating healthy stream URLs.
 */
internal class DecoderFailureTracker(
    private val maxConsecutiveFailures: Int = DEFAULT_MAX_CONSECUTIVE_FAILURES,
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

    companion object {
        const val DEFAULT_MAX_CONSECUTIVE_FAILURES = 3

        fun isDecoderError(errorCode: Int): Boolean =
            when (errorCode) {
                PlaybackException.ERROR_CODE_DECODER_INIT_FAILED,
                PlaybackException.ERROR_CODE_DECODING_FAILED,
                PlaybackException.ERROR_CODE_DECODING_RESOURCES_RECLAIMED,
                -> true

                else -> false
            }
    }
}
