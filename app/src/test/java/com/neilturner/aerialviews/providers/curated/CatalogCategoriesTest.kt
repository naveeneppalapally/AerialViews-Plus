package com.neilturner.aerialviews.providers.curated

import org.junit.jupiter.api.Assertions.*
import org.junit.jupiter.api.Test

class CatalogCategoriesTest {
    private fun segment(tags: String, id: String = "one", start: Long = 3_700_000, end: Long = 4_000_000) =
        ApprovedSegment(id, "source", "revision", start, end, "footage", start, end, tags)

    @Test fun `each of eight switches matches only explicit corresponding tags`() {
        for (category in CatalogCategory.entries) {
            for (tag in category.tags) {
                val row = segment(tag)
                assertTrue(FootagePolicy.matchesCategories(row, setOf(category)), tag)
                for (other in CatalogCategory.entries.filter { it != category }) {
                    assertFalse(FootagePolicy.matchesCategories(row, setOf(other)), "$tag must not match $other")
                }
            }
        }
    }

    @Test fun `city disabled excludes city despite seven other switches enabled`() {
        assertFalse(FootagePolicy.matchesCategories(segment("CITIES"), CatalogCategory.entries.toSet() - CatalogCategory.CITIES))
        assertFalse(FootagePolicy.matchesCategories(segment("FOREST"), setOf(CatalogCategory.ANIMALS, CatalogCategory.DRONE)))
        assertFalse(FootagePolicy.matchesCategories(segment("OTHER"), setOf(CatalogCategory.WEATHER)))
    }

    @Test fun `all enabled includes every valid tag and all disabled includes none`() {
        for (tag in FootagePolicy.themes) {
            assertTrue(FootagePolicy.matchesCategories(segment(tag), CatalogCategory.entries.toSet()))
            assertFalse(FootagePolicy.matchesCategories(segment(tag), emptySet()))
        }
    }

    @Test fun `co-primary matching uses OR without duplicating catalog duration`() {
        val row = segment("OCEAN_BEACH,DRONE")
        assertTrue(FootagePolicy.matchesCategories(row, setOf(CatalogCategory.OCEAN)))
        assertTrue(FootagePolicy.matchesCategories(row, setOf(CatalogCategory.DRONE)))
        assertFalse(FootagePolicy.matchesCategories(row, setOf(CatalogCategory.NATURE)))
        val counts = CatalogStatistics.calculate(listOf(row), setOf(CatalogCategory.OCEAN, CatalogCategory.DRONE))
        assertEquals(1, counts.enabledSegments)
        assertEquals(300_000L, counts.enabledMs)
    }

    @Test fun `two islands from one source count bounds not the source length`() {
        val rows = listOf(segment("CITIES", end = 7_300_000),
            segment("OCEAN_BEACH", id = "two", start = 8_000_000, end = 15_200_000))
        val counts = CatalogStatistics.calculate(rows, setOf(CatalogCategory.OCEAN))
        assertEquals(2, counts.totalSegments)
        assertEquals(3.0, counts.totalHours)
        assertEquals(1, counts.enabledSegments)
        assertEquals(2.0, counts.enabledHours)
    }

    @Test fun `empty catalog and disabled source retain truthful totals`() {
        assertEquals(CatalogStatistics(0, 0, 0, 0), CatalogStatistics.calculate(emptyList(), emptySet()))
        assertEquals(CatalogStatistics(300_000, 1, 0, 0),
            CatalogStatistics.calculate(listOf(segment("FOREST")), CatalogCategory.entries.toSet(), sourceEnabled = false))
    }
}
