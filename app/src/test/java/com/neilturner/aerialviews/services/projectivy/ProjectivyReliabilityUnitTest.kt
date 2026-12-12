package com.neilturner.aerialviews.services.projectivy

import kotlinx.coroutines.test.runTest
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.DisplayName
import org.junit.jupiter.api.Test

@DisplayName("Projectivy Reliability & Pacing Unit Tests")
internal class ProjectivyReliabilityUnitTest {
    private data class Item(
        val id: String,
        val source: String,
        val isYt: Boolean = source == "YT",
    )

    @Test
    @DisplayName("Should maintain configured 1:1, 4:1, and 8:1 ratios across consecutive serves and out-of-range mix levels")
    fun testRatioPacingAndClampedMixWeights() {
        val yt = (1..20).map { Item("yt$it", "YT") }
        val nonYt = (1..10).map { Item("ap$it", "APPLE") }

        // Out-of-range mix level <= 0 clamps to level 1 (1:1).
        val clampedLow =
            ProjectivyWallpaperPlanner.mixWithYouTubeWeight(
                candidates = yt + nonYt,
                sourceSelector = { it.source },
                isYouTube = { it.isYt },
                isCuratedYouTube = { it.isYt },
                youtubeWeight = 0,
                shuffle = false,
            )
        assertEquals(listOf("YT", "APPLE", "YT", "APPLE"), clampedLow.take(4).map { it.source })

        // Out-of-range mix level >= 99 clamps to level 3 (8:1).
        val clampedHigh =
            ProjectivyWallpaperPlanner.mixWithYouTubeWeight(
                candidates = yt + nonYt,
                sourceSelector = { it.source },
                isYouTube = { it.isYt },
                isCuratedYouTube = { it.isYt },
                youtubeWeight = 99,
                shuffle = false,
            )
        assertEquals(8, clampedHigh.take(9).count { it.isYt })
        assertEquals(1, clampedHigh.take(9).count { !it.isYt })
    }

    @Test
    @DisplayName("Should handle YouTube-only and non-YouTube-only candidate pools cleanly")
    fun testSingleModePools() {
        val ytOnly = (1..5).map { Item("yt$it", "YT") }
        val nonYtOnly = listOf(Item("a1", "APPLE"), Item("l1", "LOCAL"), Item("a2", "APPLE"))

        val resYt =
            ProjectivyWallpaperPlanner.mixWithYouTubeWeight(
                candidates = ytOnly,
                sourceSelector = { it.source },
                isYouTube = { it.isYt },
                isCuratedYouTube = { it.isYt },
                youtubeWeight = 2,
                shuffle = false,
            )
        assertEquals(ytOnly, resYt)

        val resNonYt =
            ProjectivyWallpaperPlanner.mixWithYouTubeWeight(
                candidates = nonYtOnly,
                sourceSelector = { it.source },
                isYouTube = { it.isYt },
                isCuratedYouTube = { it.isYt },
                youtubeWeight = 2,
                shuffle = false,
            )
        assertEquals(listOf("APPLE", "LOCAL", "APPLE"), resNonYt.map { it.source })
    }

    @Test
    @DisplayName("Should preserve pacing after skipped/suppressed YouTube videos without distorting non-YouTube turns")
    fun testPacingAfterSuppressedOrFailedVideos() =
        runTest {
            val remaining = listOf("yt_2", "yt_failed_1", "yt_failed_2", "apple_1", "yt_3", "apple_2")
            val suppressed = setOf("yt_failed_1", "yt_failed_2")

            // yt_2 is ready, yt_failed_1 & yt_failed_2 are suppressed/skipped, apple_1 is ready.
            val (extras, scanned) =
                ProjectivyWallpaperPlanner.collectAdditionalReadyBatch(
                    remainingCandidates = remaining,
                    primaryKey = "yt_1",
                    historyKeySelector = { it },
                    maxExtraCount = 7,
                    shouldSkip = { it in suppressed },
                ) { it }

            assertEquals(listOf("yt_2", "apple_1", "yt_3", "apple_2"), extras)
            assertEquals(6, scanned)

            // Verify trailing history calculation resets properly when a non-YouTube item lands.
            assertEquals(
                4,
                ProjectivyWallpaperPlanner.remainingYouTubeBeforeNonYouTube(
                    recentHistoryKeysInOrder = listOf("seg:1", "seg:2", "https://apple.example/1.mov"),
                    youtubeWeight = 2,
                ),
            )
            assertEquals(
                2,
                ProjectivyWallpaperPlanner.remainingYouTubeBeforeNonYouTube(
                    recentHistoryKeysInOrder = listOf("https://apple.example/1.mov", "seg:1", "seg:2"),
                    youtubeWeight = 2,
                ),
            )
        }

    @Test
    @DisplayName("Should preserve non-repeating rotation across candidate exhaustion")
    fun testRotationAvoidsConsecutiveRepeatOnExhaustion() {
        val candidates = listOf("a", "b", "c")
        val seenOrder = mapOf("a" to 0, "b" to 1, "c" to 2)
        val (firstOrder, cursor1) =
            ProjectivyWallpaperPlanner.prioritizeCandidates(
                candidates = candidates,
                historyKeySelector = { it },
                videoIdSelector = { null },
                recentHistoryOrder = seenOrder,
                recentVideoOrder = emptyMap(),
                rotationCursor = 0,
            )
        val (secondOrder, cursor2) =
            ProjectivyWallpaperPlanner.prioritizeCandidates(
                candidates = candidates,
                historyKeySelector = { it },
                videoIdSelector = { null },
                recentHistoryOrder = seenOrder,
                recentVideoOrder = emptyMap(),
                rotationCursor = cursor1,
            )
        assertTrue(firstOrder.first() != secondOrder.first(), "Expected distinct first items on consecutive exhausted rotations")
        assertEquals(2, cursor2)
    }
}
