package com.neilturner.aerialviews.providers.youtube

import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.DisplayName
import org.junit.jupiter.api.Test

@DisplayName("YouTube Throttling Tests")
internal class YouTubeThrottlingTest {
    @AfterEach
    fun tearDown() {
        YouTubeThrottling.clearForTest()
    }

    @Test
    @DisplayName("Should open with 45 minutes on first block")
    fun testFirstBlockOpens45Minutes() {
        YouTubeThrottling.init(InMemorySharedPreferences(mutableMapOf()))

        YouTubeThrottling.noteBotBlock()

        assertTrue(YouTubeThrottling.isBlocked())
        assertTrue(YouTubeThrottling.remainingCooldownMinutes() in 1..45)
    }

    @Test
    @DisplayName("Should not extend or escalate on repeat hits while blocked")
    fun testRepeatHitsWhileBlockedAreOneEpisode() {
        YouTubeThrottling.init(InMemorySharedPreferences(mutableMapOf()))

        YouTubeThrottling.noteBotBlock()
        val firstRemaining = YouTubeThrottling.remainingCooldownMs()
        YouTubeThrottling.noteBotBlock()
        YouTubeThrottling.noteBotBlock()

        assertEquals(1, YouTubeThrottling.consecutiveBlocksForTest())
        assertTrue(YouTubeThrottling.remainingCooldownMs() <= firstRemaining)
    }

    @Test
    @DisplayName("Should escalate exponentially across episodes")
    fun testEscalationAcrossEpisodes() {
        val prefs = InMemorySharedPreferences(mutableMapOf())
        YouTubeThrottling.init(prefs)

        YouTubeThrottling.noteBotBlock()
        assertEquals(1, YouTubeThrottling.consecutiveBlocksForTest())

        // Simulate expiry of the first episode, then a fresh block.
        prefs.edit().putLong("yt_bot_blocked_until", 0L).apply()
        YouTubeThrottling.init(prefs)
        YouTubeThrottling.noteBotBlock()

        assertEquals(2, YouTubeThrottling.consecutiveBlocksForTest())
        assertTrue(YouTubeThrottling.remainingCooldownMinutes() in 46..90)
    }

    @Test
    @DisplayName("Should survive process death via persisted state")
    fun testPersistenceAcrossRestart() {
        val prefs = InMemorySharedPreferences(mutableMapOf())
        YouTubeThrottling.init(prefs)
        YouTubeThrottling.noteBotBlock()
        assertTrue(YouTubeThrottling.isBlocked())

        // Fresh process: re-init from the same prefs must restore the gate.
        YouTubeThrottling.init(prefs)

        assertTrue(YouTubeThrottling.isBlocked())
        assertEquals(1, YouTubeThrottling.consecutiveBlocksForTest())
    }

    @Test
    @DisplayName("Should reset on proven extraction success")
    fun testSuccessResets() {
        YouTubeThrottling.init(InMemorySharedPreferences(mutableMapOf()))
        YouTubeThrottling.noteBotBlock()
        assertTrue(YouTubeThrottling.isBlocked())

        YouTubeThrottling.noteExtractionSuccess()

        assertFalse(YouTubeThrottling.isBlocked())
        assertEquals(0, YouTubeThrottling.consecutiveBlocksForTest())
    }

    @Test
    @DisplayName("Should prioritize throttling reason over catalog and generic fallback messages")
    fun testResolvePlaybackBlockedMessagePriority() {
        assertEquals(
            "YouTube rate-limited — cooling down for 45 min",
            YouTubeThrottling.resolvePlaybackBlockedMessage(
                throttlingReason = "YouTube rate-limited — cooling down for 45 min",
                fetchSummary = "Fetch summary",
                curatedUnavailableMessage = "Catalog unavailable",
                fallbackMessage = "Generic loading error",
            ),
        )
        assertEquals(
            "Fetch summary",
            YouTubeThrottling.resolvePlaybackBlockedMessage(
                throttlingReason = null,
                fetchSummary = "Fetch summary",
                curatedUnavailableMessage = "Catalog unavailable",
                fallbackMessage = "Generic loading error",
            ),
        )
        assertEquals(
            "Catalog unavailable",
            YouTubeThrottling.resolvePlaybackBlockedMessage(
                throttlingReason = "  ",
                fetchSummary = "",
                curatedUnavailableMessage = "Catalog unavailable",
                fallbackMessage = "Generic loading error",
            ),
        )
        assertEquals(
            "Generic loading error",
            YouTubeThrottling.resolvePlaybackBlockedMessage(
                throttlingReason = null,
                fetchSummary = null,
                curatedUnavailableMessage = null,
                fallbackMessage = "Generic loading error",
            ),
        )
    }

    @Test
    @DisplayName("Repeated playback failures on same video do not trip global outage until 5 distinct videos fail")
    fun testPlaybackFailureThresholdAndRecovery() {
        var now = 5_000_000L
        YouTubeThrottling.setClockForTest { now }
        YouTubeThrottling.init(InMemorySharedPreferences(mutableMapOf()))

        // Repeated retries on the same broken video stay isolated to that video.
        YouTubeThrottling.noteVideoPlaybackFailure("playfail001", permanent = false)
        YouTubeThrottling.noteVideoPlaybackFailure("playfail001", permanent = false)
        assertTrue(YouTubeThrottling.isVideoSuppressed("playfail001"))
        assertFalse(YouTubeThrottling.isIncidentCooldownActive())

        // Three more distinct failures (total 4 distinct) stay below playback threshold 5.
        YouTubeThrottling.noteVideoPlaybackFailure("playfail002", permanent = false)
        YouTubeThrottling.noteVideoPlaybackFailure("playfail003", permanent = false)
        YouTubeThrottling.noteVideoPlaybackFailure("playfail004", permanent = false)
        assertFalse(YouTubeThrottling.isIncidentCooldownActive())

        // 5th distinct video trips widespread incident cooldown.
        YouTubeThrottling.noteVideoPlaybackFailure("playfail005", permanent = false)
        assertTrue(YouTubeThrottling.isIncidentCooldownActive())
        assertTrue(YouTubeThrottling.activeCooldownRemainingMs() >= 14L * 60_000L)

        // Advance past cooldown and verify playback success clears outage counters.
        now += 20L * 60_000L
        assertFalse(YouTubeThrottling.isIncidentCooldownActive())
        YouTubeThrottling.noteVideoPlaybackSuccess("playhealthy1")
        assertEquals(0L, YouTubeThrottling.activeCooldownRemainingMs())
        assertEquals(0, YouTubeThrottling.consecutiveGlobalFailuresForTest())
    }
}
