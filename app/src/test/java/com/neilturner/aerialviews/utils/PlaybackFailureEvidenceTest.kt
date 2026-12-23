package com.neilturner.aerialviews.utils

import androidx.media3.common.PlaybackException
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test

class PlaybackFailureEvidenceTest {
    @Test
    fun `old window or period cannot consume the active frame-drop budget even on the same player`() {
        val now = Any()
        val old = Any()
        val p = Any()

        fun active(
            event: Any = now,
            current: Any = now,
            index: Int = 0,
            period: Any? = p,
        ) = PlaybackFailureEvidence.currentDrop(event, current, now, index, 0, 0, period, p)
        assertTrue(active())
        assertFalse(active(event = old))
        assertFalse(active(event = old, current = old))
        assertFalse(active(index = 1))
        assertFalse(active(period = Any()))
        assertFalse(active(period = null))
    }

    @Test
    fun `only a real final clock near the known shortened clipped duration proves an early end`() {
        assertTrue(PlaybackFailureEvidence.earlyClipEnd(180_000, 75_000, 74_200))
        assertFalse(PlaybackFailureEvidence.earlyClipEnd(180_000, 180_000, 180_000))
        assertFalse(PlaybackFailureEvidence.earlyClipEnd(180_000, 179_000, 179_000))
        assertFalse(PlaybackFailureEvidence.earlyClipEnd(180_000, 75_000, 200))
        assertFalse(PlaybackFailureEvidence.earlyClipEnd(180_000, -1, 0))
    }

    @Test
    fun `only specific typed renderer evidence maps to decoder causes`() {
        assertEquals(
            RendererFailure.RESOURCES_RECLAIMED,
            PlaybackFailureEvidence.rendererFailure(PlaybackException.ERROR_CODE_DECODING_RESOURCES_RECLAIMED),
        )
        assertEquals(
            RendererFailure.UNSUPPORTED_CODEC,
            PlaybackFailureEvidence.rendererFailure(PlaybackException.ERROR_CODE_DECODING_FORMAT_UNSUPPORTED),
        )
        assertEquals(
            RendererFailure.AUDIO_OUTPUT_WRITE,
            PlaybackFailureEvidence.rendererFailure(PlaybackException.ERROR_CODE_AUDIO_TRACK_WRITE_FAILED),
        )
        assertNull(PlaybackFailureEvidence.rendererFailure(PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_FAILED))
    }
}
