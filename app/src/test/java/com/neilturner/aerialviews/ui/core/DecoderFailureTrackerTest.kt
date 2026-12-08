package com.neilturner.aerialviews.ui.core

import androidx.media3.common.PlaybackException
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test

class DecoderFailureTrackerTest {
    @Test
    fun `isDecoderError classifies codec init decoding and reclaimed failures`() {
        assertTrue(DecoderFailureTracker.isDecoderError(PlaybackException.ERROR_CODE_DECODER_INIT_FAILED))
        assertTrue(DecoderFailureTracker.isDecoderError(PlaybackException.ERROR_CODE_DECODING_FAILED))
        assertTrue(DecoderFailureTracker.isDecoderError(PlaybackException.ERROR_CODE_DECODING_RESOURCES_RECLAIMED))
        assertFalse(DecoderFailureTracker.isDecoderError(PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_FAILED))
        assertFalse(DecoderFailureTracker.isDecoderError(PlaybackException.ERROR_CODE_IO_BAD_HTTP_STATUS))
    }

    @Test
    fun `trips threshold only after max consecutive failures and resets cleanly`() {
        val tracker = DecoderFailureTracker(maxConsecutiveFailures = 3)

        assertFalse(tracker.recordFailure())
        assertEquals(1, tracker.currentCount())
        assertFalse(tracker.recordFailure())
        assertEquals(2, tracker.currentCount())

        tracker.reset()
        assertEquals(0, tracker.currentCount())

        assertFalse(tracker.recordFailure())
        assertFalse(tracker.recordFailure())
        assertTrue(tracker.recordFailure())
        assertEquals(3, tracker.currentCount())
    }
}
