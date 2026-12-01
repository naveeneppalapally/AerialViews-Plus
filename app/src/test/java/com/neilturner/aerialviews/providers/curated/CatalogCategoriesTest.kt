package com.neilturner.aerialviews.providers.curated

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test

class CatalogCategoriesTest {
    private fun segment(
        tags: String,
        id: String = "one",
        start: Long = 3_700_000,
        end: Long = 4_000_000,
    ) = ApprovedSegment(id, "source", "revision", start, end, "footage", start, end, tags)

    @Test fun `each of ten theme checkboxes matches only its explicit tag`() {
        for (theme in FootagePolicy.themes) {
            val row = segment(theme)
            assertTrue(FootagePolicy.matchesThemes(row, setOf(theme)), theme)
            for (other in FootagePolicy.themes.filter { it != theme }) {
                assertFalse(FootagePolicy.matchesThemes(row, setOf(other)), "$theme must not match $other")
            }
        }
    }

    @Test fun `city unchecked excludes city despite remaining themes checked`() {
        assertFalse(FootagePolicy.matchesThemes(segment("CITIES"), FootagePolicy.themes - "CITIES"))
        assertFalse(FootagePolicy.matchesThemes(segment("FOREST"), setOf("ANIMALS", "DRONE")))
        assertFalse(FootagePolicy.matchesThemes(segment("OTHER"), setOf("WEATHER")))
    }

    @Test fun `all checked includes every valid tag and all unchecked includes none`() {
        for (tag in FootagePolicy.themes) {
            assertTrue(FootagePolicy.matchesThemes(segment(tag), FootagePolicy.themes))
            assertFalse(FootagePolicy.matchesThemes(segment(tag), emptySet()))
        }
    }

    @Test fun `co-primary matching uses OR without duplicating catalog duration`() {
        val row = segment("OCEAN_BEACH,DRONE")
        assertTrue(FootagePolicy.matchesThemes(row, setOf("OCEAN_BEACH")))
        assertTrue(FootagePolicy.matchesThemes(row, setOf("DRONE")))
        assertFalse(FootagePolicy.matchesThemes(row, setOf("NATURE")))
        val counts = CatalogStatistics.calculate(listOf(row), setOf("OCEAN_BEACH", "DRONE"))
        assertEquals(1, counts.enabledSegments)
        assertEquals(300_000L, counts.enabledMs)
    }

    @Test fun `two islands from one source count bounds not the source length`() {
        val rows =
            listOf(
                segment("CITIES", end = 7_300_000),
                segment("OCEAN_BEACH", id = "two", start = 8_000_000, end = 15_200_000),
            )
        val counts = CatalogStatistics.calculate(rows, setOf("OCEAN_BEACH"))
        assertEquals(2, counts.totalSegments)
        assertEquals(3.0, counts.totalHours)
        assertEquals(1, counts.enabledSegments)
        assertEquals(2.0, counts.enabledHours)
    }

    @Test fun `empty catalog and disabled source retain truthful totals`() {
        assertEquals(CatalogStatistics(0, 0, 0, 0), CatalogStatistics.calculate(emptyList(), emptySet()))
        assertEquals(
            CatalogStatistics(300_000, 1, 0, 0),
            CatalogStatistics.calculate(listOf(segment("FOREST")), FootagePolicy.themes, sourceEnabled = false),
        )
    }
}
