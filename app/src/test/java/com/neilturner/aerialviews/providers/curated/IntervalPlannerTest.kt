package com.neilturner.aerialviews.providers.curated

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNotNull
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test

class IntervalPlannerTest {
    @Test fun `subtract agrees with independent point oracle including overlapping unordered blocks`() {
        // Every possible watched mask in ten units, with redundant and reverse-ordered spans.
        for (mask in 0 until 1024) {
            val blocked = (0 until 10).filter { mask and (1 shl it) != 0 }.map { FootageInterval(it.toLong(), it + 1L) }
            for (start in 0 until 10) {
                for (end in start + 1..10) {
                    val result = IntervalPlanner.subtract(FootageInterval(start.toLong(), end.toLong()), (blocked + blocked).reversed())
                    for (point in start until end) {
                        assertEquals(mask and (1 shl point) == 0, result.any { point >= it.startMs && point < it.endMs })
                    }
                    assertTrue(result.zipWithNext().all { (a, b) -> a.endMs < b.startMs })
                }
            }
        }
    }

    @Test fun `eight minute portions preserve a usable three minute tail`() {
        assertEquals(FootageInterval(0, 360000), IntervalPlanner.select(listOf(FootageInterval(0, 540000)), 480000))
        assertEquals(FootageInterval(0, 300001), IntervalPlanner.select(listOf(FootageInterval(0, 480001)), 480000))
        assertEquals(FootageInterval(0, 480000), IntervalPlanner.select(listOf(FootageInterval(0, 36_000_000)), 480000))
        assertNull(IntervalPlanner.select(listOf(FootageInterval(0, 179999)), 480000))
    }

    @Test fun `short residuals never concatenate across seek gaps`() {
        assertNull(IntervalPlanner.select(listOf(FootageInterval(0, 120000), FootageInterval(150000, 270000)), 480000))
        assertEquals(
            FootageInterval(150000, 450000),
            IntervalPlanner.select(listOf(FootageInterval(0, 120000), FootageInterval(150000, 450000)), 480000),
        )
    }

    @Test fun `canonical duplicate spans translate into each source timeline while same source relabel stays blocked`() {
        val island = ApprovedSegment("s", "new-source", "r", 3700000, 4300000, "family", 100000, 700000, "FOREST,OCEAN_BEACH")
        val cross = FootageReservation("old", "other", "old-source", 0, 100000, "family", 200000, 300000, 0)
        val relabel = FootageReservation("old2", "other2", "new-source", 4000000, 4100000, "old-family", 0, 100000, 0)
        assertEquals(
            listOf(FootageInterval(3700000, 3800000), FootageInterval(3900000, 4000000), FootageInterval(4100000, 4300000)),
            IntervalPlanner.available(island, listOf(cross, relabel)),
        )
    }

    @Test fun `all partitioned portions stay within policy and no minutes are duplicated`() {
        for (length in 180000L..2_000_000L step 1379) {
            var pending = listOf(FootageInterval(0, length))
            var previousEnd = 0L
            var consumed = 0L
            while (true) {
                val next = IntervalPlanner.select(pending, 480000) ?: break
                assertEquals(previousEnd, next.startMs)
                assertTrue(next.durationMs in 180000..480000)
                consumed += next.durationMs
                previousEnd = next.endMs
                pending = IntervalPlanner.subtract(FootageInterval(0, length), listOf(FootageInterval(0, consumed)))
            }
            assertEquals(length, consumed + pending.sumOf { it.durationMs })
            assertTrue(pending.all { it.durationMs < 180000 })
        }
    }

    @Test fun `legacy and missing proof cannot enter verified only mode`() {
        val s = ApprovedSegment("s", "src", "r", 0, 300000, "f", 0, 300000, "FOREST")
        assertTrue(FootagePolicy.eligible(s, false))
        assertFalse(FootagePolicy.eligible(s, true))
        assertFalse(FootagePolicy.eligible(s.copy(auditStatus = "AUTOMATED_AUDIT_APPROVED"), true))
        assertTrue(FootagePolicy.eligible(s.copy(auditStatus = "AUTOMATED_AUDIT_APPROVED", evidenceIdentity = "proof"), true))
        assertFalse(FootagePolicy.eligible(s.copy(auditStatus = "REVIEWED_SEGMENT"), true))
        assertTrue(FootagePolicy.eligible(s.copy(auditStatus = "REVIEWED_SEGMENT", evidenceIdentity = "proof"), true))
        assertFalse(FootagePolicy.eligible(s.copy(auditStatus = "REVIEWED_SEGMENT", evidenceIdentity = "proof", legacyShort = true), true))
    }

    @Test fun `random selection picks varied spots inside multi-hour spans without leaving unusable scraps`() {
        val threeHours = 3 * 60 * 60_000L
        val picks =
            (0..19).map { seed ->
                val picked =
                    IntervalPlanner.select(
                        available = listOf(FootageInterval(15_000L, 15_000L + threeHours)),
                        maximumMs = 480_000L,
                        minimumMs = 180_000L,
                        random = kotlin.random.Random(seed),
                    )
                assertNotNull(picked)
                picked!!
            }

        assertTrue(picks.map { it.startMs }.toSet().size > 1)
        for (picked in picks) {
            assertEquals(480_000L, picked.durationMs)
            val left =
                IntervalPlanner.subtract(
                    FootageInterval(15_000L, 15_000L + threeHours),
                    listOf(picked),
                )
            assertTrue(left.all { it.durationMs >= 180_000L })
        }
    }
}
