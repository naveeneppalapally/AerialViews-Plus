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
    fun malformedKeysCannotTripEitherBreaker() {
        YouTubeThrottling.init(InMemorySharedPreferences(mutableMapOf()))
        listOf(
            "a",
            "b",
            "https://example.org/abcdefghijk",
            "https://example.org/watch?v=abcdefghijk",
            "youtube.com/watch?v=short",
            "https://youtube.com/channel/abcdefghijk",
        ).forEach {
            YouTubeThrottling.noteVideoExtractionFailure(it)
            YouTubeThrottling.noteVideoPlaybackFailure(it)
            assertFalse(YouTubeThrottling.isVideoSuppressed(it))
        }
        assertFalse(YouTubeThrottling.isYouTubeUnavailable())
        assertEquals(0, YouTubeThrottling.consecutiveGlobalFailuresForTest())
        assertEquals(0, YouTubeThrottling.consecutivePlaybackFailuresForTest())
        assertEquals("-_JVIb8Hrbc", YouTubeThrottling.normalizeVideoKey("https://youtu.be/-_JVIb8Hrbc?t=30"))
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
        assertEquals(0, YouTubeThrottling.consecutivePlaybackFailuresForTest())
    }

    @Test
    @DisplayName("Extraction incident threshold counts strictly distinct video IDs and resets after success")
    fun testDistinctExtractionFailureSequences() {
        var now = 10_000_000L
        YouTubeThrottling.setClockForTest { now }

        // A, A, A -> no global outage
        YouTubeThrottling.init(InMemorySharedPreferences(mutableMapOf()))
        repeat(3) { YouTubeThrottling.noteVideoExtractionFailure("dQw4w9WgXcQ") }
        assertFalse(YouTubeThrottling.isIncidentCooldownActive())
        assertEquals(1, YouTubeThrottling.consecutiveGlobalFailuresForTest())

        // A, B, A -> no global outage (same video across URL & bare ID form normalizes identically)
        YouTubeThrottling.clearForTest()
        YouTubeThrottling.setClockForTest { now }
        YouTubeThrottling.init(InMemorySharedPreferences(mutableMapOf()))
        YouTubeThrottling.noteVideoExtractionFailure("https://www.youtube.com/watch?v=vidAlpha001")
        YouTubeThrottling.noteVideoExtractionFailure("vidBravo002")
        YouTubeThrottling.noteVideoExtractionFailure("vidAlpha001")
        assertFalse(YouTubeThrottling.isIncidentCooldownActive())
        assertEquals(2, YouTubeThrottling.consecutiveGlobalFailuresForTest())

        // A, B, A, B -> no global outage
        YouTubeThrottling.noteVideoExtractionFailure("https://youtu.be/vidBravo002")
        assertFalse(YouTubeThrottling.isIncidentCooldownActive())
        assertEquals(2, YouTubeThrottling.consecutiveGlobalFailuresForTest())

        // A, B, C -> triggers extraction outage
        YouTubeThrottling.noteVideoExtractionFailure("vidCharlie3")
        assertTrue(YouTubeThrottling.isIncidentCooldownActive())
        assertEquals("extraction", YouTubeThrottling.activeIncidentStageForTest())
        // Counter resets after tripping so expiry cannot retrigger on 1 failure.
        assertEquals(0, YouTubeThrottling.consecutiveGlobalFailuresForTest())

        // A, B, success, C -> no global outage
        YouTubeThrottling.clearForTest()
        YouTubeThrottling.setClockForTest { now }
        YouTubeThrottling.init(InMemorySharedPreferences(mutableMapOf()))
        YouTubeThrottling.noteVideoExtractionFailure("vidAlpha001")
        YouTubeThrottling.noteVideoExtractionFailure("vidBravo002")
        YouTubeThrottling.noteExtractionSuccess("vidSuccess1")
        assertEquals(0, YouTubeThrottling.consecutiveGlobalFailuresForTest())
        YouTubeThrottling.noteVideoExtractionFailure("vidCharlie3")
        assertFalse(YouTubeThrottling.isIncidentCooldownActive())
        assertEquals(1, YouTubeThrottling.consecutiveGlobalFailuresForTest())
    }

    @Test
    @DisplayName("Playback outage requires 5 distinct videos and is not hidden by extraction success")
    fun testDistinctPlaybackSequencesAndExtractionIsolation() {
        var now = 20_000_000L
        YouTubeThrottling.setClockForTest { now }
        val prefs = InMemorySharedPreferences(mutableMapOf())
        YouTubeThrottling.init(prefs)

        // A, B, A, B, C, D + malformed IDs + extraction success -> still 4 distinct playback failures
        YouTubeThrottling.noteVideoPlaybackFailure("pVidA000001")
        YouTubeThrottling.noteVideoPlaybackFailure("pVidB000002")
        YouTubeThrottling.noteVideoPlaybackFailure("pVidA000001")
        YouTubeThrottling.noteVideoPlaybackFailure("pVidB000002")
        YouTubeThrottling.noteVideoPlaybackFailure("pVidC000003")
        YouTubeThrottling.noteVideoPlaybackFailure("pVidD000004")
        YouTubeThrottling.noteVideoPlaybackFailure("")
        YouTubeThrottling.noteVideoPlaybackFailure("https://www.youtube.com/watch")
        YouTubeThrottling.noteExtractionSuccess("pVidE000005")
        assertFalse(YouTubeThrottling.isIncidentCooldownActive())
        assertEquals(4, YouTubeThrottling.consecutivePlaybackFailuresForTest())

        // 5th distinct playback failure trips playback outage; extraction success cannot clear it.
        YouTubeThrottling.noteVideoPlaybackFailure("pVidE000005")
        assertTrue(YouTubeThrottling.isIncidentCooldownActive())
        assertEquals("playback", YouTubeThrottling.activeIncidentStageForTest())
        YouTubeThrottling.noteExtractionSuccess("otherOk0001")
        assertTrue(YouTubeThrottling.isIncidentCooldownActive())

        // Real playback success clears playback outage; A..D, success, E does not trip.
        YouTubeThrottling.noteVideoPlaybackSuccess("pVidHealthy")
        assertFalse(YouTubeThrottling.isIncidentCooldownActive())
        listOf("pVidA000001", "pVidB000002", "pVidC000003", "pVidD000004").forEach {
            YouTubeThrottling.noteVideoPlaybackFailure(it)
        }
        YouTubeThrottling.noteVideoPlaybackSuccess("pVidHealthy")
        YouTubeThrottling.noteVideoPlaybackFailure("pVidE000005")
        assertFalse(YouTubeThrottling.isIncidentCooldownActive())
        assertEquals(1, YouTubeThrottling.consecutivePlaybackFailuresForTest())
    }

    @Test
    @DisplayName("Expired incidents stay persisted cleanly without immediate retrigger after restart")
    fun testPersistenceAndExpiredIncidentDoesNotRetriggerImmediately() {
        var now = 30_000_000L
        val prefs = InMemorySharedPreferences(mutableMapOf())
        YouTubeThrottling.setClockForTest { now }
        YouTubeThrottling.init(prefs)

        YouTubeThrottling.noteVideoExtractionFailure("expA0000001")
        YouTubeThrottling.noteVideoExtractionFailure("expB0000002")
        // Simulate process restart mid-sequence: distinct keys persist safely.
        YouTubeThrottling.init(prefs)
        assertEquals(2, YouTubeThrottling.consecutiveGlobalFailuresForTest())

        YouTubeThrottling.noteVideoExtractionFailure("expC0000003")
        assertTrue(YouTubeThrottling.isIncidentCooldownActive())

        // Advance past 15m incident cooldown and restart process: 1 single failure must not retrigger!
        now += 20L * 60_000L
        YouTubeThrottling.init(prefs)
        assertFalse(YouTubeThrottling.isIncidentCooldownActive())
        YouTubeThrottling.noteVideoExtractionFailure("expD0000004")
        assertFalse(YouTubeThrottling.isIncidentCooldownActive())
        assertEquals(1, YouTubeThrottling.consecutiveGlobalFailuresForTest())
    }
}
