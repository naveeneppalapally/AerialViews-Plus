package com.neilturner.aerialviews.services.projectivy

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.DisplayName
import org.junit.jupiter.api.Test

@DisplayName("Projectivy Prepared Wallpaper Cache Tests")
internal class ProjectivyPreparedWallpaperCacheTest {
    @Test
    @DisplayName("Prepared entry stays valid within maxAge when config signature matches and rejects stale or mismatched entries")
    fun testPreparedEntryValidity() {
        val youtubeMaxAge = ProjectivyPreparedWallpaperCache.maxAgeMsFor(isYouTubeVideo = true)
        val staticMaxAge = ProjectivyPreparedWallpaperCache.maxAgeMsFor(isYouTubeVideo = false)
        assertTrue(youtubeMaxAge < staticMaxAge)

        val prepared =
            PreparedWallpaperEntry(
                media = "vid1",
                wallpaper = "wp1",
                upcomingCandidates = listOf("vid2"),
                nextRotationCursor = 2,
                configSignature = "sig-v1",
                preparedAtMs = 1_000_000L,
                maxAgeMs = youtubeMaxAge,
            )

        assertTrue(prepared.isValid(expectedSignature = "sig-v1", nowMs = 1_000_000L))
        assertTrue(prepared.isValid(expectedSignature = "sig-v1", nowMs = 1_000_000L + youtubeMaxAge - 1L))
        assertFalse(prepared.isValid(expectedSignature = "sig-v1", nowMs = 1_000_000L + youtubeMaxAge))
        assertFalse(prepared.isValid(expectedSignature = "sig-v2", nowMs = 1_000_001L))
        assertFalse(prepared.isValid(expectedSignature = "sig-v1", nowMs = 999_999L))
    }

    @Test
    @DisplayName("Candidate pool assessment separates empty, stale-but-usable, and fresh states")
    fun testAssessCandidatePool() {
        val ttl = 120_000L
        assertEquals(
            CandidatePoolFreshness.EMPTY,
            ProjectivyPreparedWallpaperCache.assessCandidatePool(
                candidates = emptyList<String>(),
                cachedAtMs = 10_000L,
                nowMs = 20_000L,
                ttlMs = ttl,
                hasUnseenInPool = false,
            ),
        )

        assertEquals(
            CandidatePoolFreshness.FRESH,
            ProjectivyPreparedWallpaperCache.assessCandidatePool(
                candidates = listOf("a", "b"),
                cachedAtMs = 10_000L,
                nowMs = 10_000L + ttl - 1L,
                ttlMs = ttl,
                hasUnseenInPool = true,
            ),
        )

        assertEquals(
            CandidatePoolFreshness.STALE_USABLE,
            ProjectivyPreparedWallpaperCache.assessCandidatePool(
                candidates = listOf("a", "b"),
                cachedAtMs = 10_000L,
                nowMs = 10_000L + ttl,
                ttlMs = ttl,
                hasUnseenInPool = true,
            ),
        )

        assertEquals(
            CandidatePoolFreshness.STALE_USABLE,
            ProjectivyPreparedWallpaperCache.assessCandidatePool(
                candidates = listOf("a", "b"),
                cachedAtMs = 10_000L,
                nowMs = 20_000L,
                ttlMs = ttl,
                hasUnseenInPool = false,
            ),
        )

        assertEquals(
            CandidatePoolFreshness.FRESH,
            ProjectivyPreparedWallpaperCache.assessCandidatePool(
                candidates = listOf("only"),
                cachedAtMs = 10_000L,
                nowMs = 20_000L,
                ttlMs = ttl,
                hasUnseenInPool = false,
            ),
        )
    }
}
