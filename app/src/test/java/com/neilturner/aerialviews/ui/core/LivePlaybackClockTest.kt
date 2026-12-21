package com.neilturner.aerialviews.ui.core

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test

class LivePlaybackClockTest {
    @Test
    fun onlyActiveIntervalsConsumeBudget() {
        val item = VideoState()
        assertEquals(0L, item.livePlayedMs(1_000, false)) // preparing
        assertEquals(0L, item.livePlayedMs(5_000, true))
        assertEquals(4_000L, item.livePlayedMs(9_000, false)) // pause or rebuffer
        assertEquals(4_000L, item.livePlayedMs(39_000, false))
        assertEquals(4_000L, item.livePlayedMs(49_000, true))
        assertEquals(10_000L, item.livePlayedMs(55_000, true))
    }

    @Test
    fun repeatedReadyAndItemReplacementDoNotDoubleCount() {
        val first = VideoState()
        first.livePlayedMs(500, true)
        assertEquals(0L, first.livePlayedMs(500, true))
        assertEquals(500L, first.livePlayedMs(1_000, true))
        assertEquals(500L, first.livePlayedMs(1_000, false))
        assertEquals(0L, VideoState().livePlayedMs(2_000, true))
    }
}
