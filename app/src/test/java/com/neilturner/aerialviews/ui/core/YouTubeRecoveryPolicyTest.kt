package com.neilturner.aerialviews.ui.core

import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNotEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.DisplayName
import org.junit.jupiter.api.Test

class YouTubeRecoveryPolicyTest {
    @AfterEach
    fun tearDown() {
        YouTubeRecoveryPolicy.setRetryDelayOverrideForTest(null)
    }

    @Test
    @DisplayName("nextRetryDelayMs honors active throttling cooldown and caps exponential backoff")
    fun nextRetryDelayRespectsCooldownAndCap() {
        assertEquals(30_000L, YouTubeRecoveryPolicy.nextRetryDelayMs(attempt = 0, throttlingCooldownRemainingMs = 0L))
        assertEquals(60_000L, YouTubeRecoveryPolicy.nextRetryDelayMs(attempt = 1, throttlingCooldownRemainingMs = 0L))
        assertEquals(120_000L, YouTubeRecoveryPolicy.nextRetryDelayMs(attempt = 2, throttlingCooldownRemainingMs = 0L))
        assertEquals(240_000L, YouTubeRecoveryPolicy.nextRetryDelayMs(attempt = 3, throttlingCooldownRemainingMs = 0L))
        assertEquals(300_000L, YouTubeRecoveryPolicy.nextRetryDelayMs(attempt = 4, throttlingCooldownRemainingMs = 0L))
        assertEquals(300_000L, YouTubeRecoveryPolicy.nextRetryDelayMs(attempt = 99, throttlingCooldownRemainingMs = 0L))

        assertEquals(
            900_000L,
            YouTubeRecoveryPolicy.nextRetryDelayMs(attempt = 0, throttlingCooldownRemainingMs = 900_000L),
        )
        assertEquals(
            30_000L,
            YouTubeRecoveryPolicy.nextRetryDelayMs(attempt = 0, throttlingCooldownRemainingMs = 5_000L),
        )
    }

    @Test
    @DisplayName("burnInShiftPx cycles across distinct non-zero coordinates scaled by display density")
    fun burnInShiftCyclesAcrossPositions() {
        val origin = YouTubeRecoveryPolicy.burnInShiftPx(tick = 0, density = 2f)
        val firstShift = YouTubeRecoveryPolicy.burnInShiftPx(tick = 1, density = 2f)
        val secondShift = YouTubeRecoveryPolicy.burnInShiftPx(tick = 2, density = 2f)
        val wrapped = YouTubeRecoveryPolicy.burnInShiftPx(tick = 5, density = 2f)

        assertEquals(0f to 0f, origin)
        assertNotEquals(origin, firstShift)
        assertNotEquals(firstShift, secondShift)
        assertEquals(origin, wrapped)
        assertTrue(firstShift.first != 0f && firstShift.second != 0f)
    }

    @Test
    @DisplayName("shouldRefreshPlaylistOnYouTubeRecovery refreshes only when mixed session lacks YouTube and cooldown elapsed")
    fun mixedRecoveryRefreshRespectsGuardsAndCooldown() {
        assertTrue(
            YouTubeRecoveryPolicy.shouldRefreshPlaylistOnYouTubeRecovery(
                youtubeEnabled = true,
                youtubeCurrentlyUnavailable = false,
                playlistHasYouTube = false,
                lastRefreshAttemptElapsedMs = 0L,
                nowElapsedMs = 1_000L,
            ),
        )
        assertFalse(
            YouTubeRecoveryPolicy.shouldRefreshPlaylistOnYouTubeRecovery(
                youtubeEnabled = false,
                youtubeCurrentlyUnavailable = false,
                playlistHasYouTube = false,
                lastRefreshAttemptElapsedMs = 0L,
                nowElapsedMs = 1_000L,
            ),
        )
        assertFalse(
            YouTubeRecoveryPolicy.shouldRefreshPlaylistOnYouTubeRecovery(
                youtubeEnabled = true,
                youtubeCurrentlyUnavailable = true,
                playlistHasYouTube = false,
                lastRefreshAttemptElapsedMs = 0L,
                nowElapsedMs = 1_000L,
            ),
        )
        assertFalse(
            YouTubeRecoveryPolicy.shouldRefreshPlaylistOnYouTubeRecovery(
                youtubeEnabled = true,
                youtubeCurrentlyUnavailable = false,
                playlistHasYouTube = true,
                lastRefreshAttemptElapsedMs = 0L,
                nowElapsedMs = 1_000L,
            ),
        )
        assertFalse(
            YouTubeRecoveryPolicy.shouldRefreshPlaylistOnYouTubeRecovery(
                youtubeEnabled = true,
                youtubeCurrentlyUnavailable = false,
                playlistHasYouTube = false,
                lastRefreshAttemptElapsedMs = 50_000L,
                nowElapsedMs = 80_000L,
            ),
        )
        assertTrue(
            YouTubeRecoveryPolicy.shouldRefreshPlaylistOnYouTubeRecovery(
                youtubeEnabled = true,
                youtubeCurrentlyUnavailable = false,
                playlistHasYouTube = false,
                lastRefreshAttemptElapsedMs = 50_000L,
                nowElapsedMs = 115_000L,
            ),
        )
    }
}
