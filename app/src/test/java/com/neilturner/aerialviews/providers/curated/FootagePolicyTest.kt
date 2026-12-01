package com.neilturner.aerialviews.providers.curated

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test

class FootagePolicyTest {
    private val source =
        ApprovedSource("source", "revision", "https://example.invalid/permitted-original.mp4", "Fixture", "Fixture creator", 9_000_000)
    private val segment =
        ApprovedSegment("segment", "source", "revision", 3_700_000, 4_000_000, "canonical", 0, 300_000, "OCEAN_BEACH,FOREST")

    @Test fun `two clean islands share one source without sharing segment identity`() {
        FootagePolicy.validate(segment, source)
        FootagePolicy.validate(
            segment.copy(segmentId = "second", startMs = 4_300_000, endMs = 4_600_000, footageStartMs = 600_000, footageEndMs = 900_000),
            source,
        )
    }

    @Test fun `all themes share the same permanent reservation`() {
        val history = FootageReservation("reservation", "old-segment", "other-source", 500_000, 800_000, "canonical", 0, 300_000, 0)
        assertTrue(FootagePolicy.matchesTheme(segment, "OCEAN_BEACH"))
        assertTrue(FootagePolicy.matchesTheme(segment, "FOREST"))
        assertTrue(FootagePolicy.overlaps(segment, history))
        assertFalse(FootagePolicy.matchesTheme(segment, "SNOW_MOUNTAINS"))
    }

    @Test fun `catalog relabeling cannot bypass source interval history`() {
        val history = FootageReservation("reservation", "old-segment", "source", 3_700_000, 4_000_000, "old-mapping", 0, 300_000, 0)
        assertTrue(FootagePolicy.overlaps(segment, history))
    }

    @Test fun `half open adjacent canonical intervals remain unseen`() {
        val history = FootageReservation("reservation", "old", "other", 0, 300_000, "canonical", 300_000, 600_000, 0)
        assertFalse(FootagePolicy.overlaps(segment, history))
    }

    @Test fun `post trim duration stale revisions invalid themes and duplicate themes fail`() {
        for (invalid in listOf(
            segment.copy(endMs = segment.startMs + 179_999),
            segment.copy(sourceRevision = "stale"),
            segment.copy(themes = "OTHER,FOREST"),
            segment.copy(themes = "OCEAN_BEACH,OCEAN_BEACH"),
            segment.copy(footageEndMs = 1),
        )) {
            assertThrows(IllegalArgumentException::class.java) { FootagePolicy.validate(invalid, source) }
        }
    }

    @Test fun `short legacy migration keeps positive exact bounds without weakening new policy`() {
        val short = segment.copy(endMs = segment.startMs + 90_000, footageEndMs = 90_000)
        assertThrows(IllegalArgumentException::class.java) { FootagePolicy.validate(short, source) }
        FootagePolicy.validate(short.copy(legacyShort = true), source)
        assertThrows(IllegalArgumentException::class.java) {
            FootagePolicy.validate(short.copy(legacyShort = true, endMs = short.startMs), source)
        }
    }

    @Test fun `seeks use clipped timeline never source offset and exclude end`() {
        assertEquals(0, FootagePolicy.clippedPosition(segment, -100))
        assertEquals(299_999, FootagePolicy.clippedPosition(segment, 3_900_000))
        assertEquals(1000, FootagePolicy.clippedPosition(segment, 1000))
    }
}
