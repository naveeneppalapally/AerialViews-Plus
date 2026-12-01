package com.neilturner.aerialviews.ui.helpers

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test

internal class OverlayHelperTest {
    @Test
    fun `single active corner keeps full usable row width`() {
        assertEquals(
            1196 to 1196,
            OverlayHelper.computeCornerMaxWidths(
                leftWidths = listOf(800),
                rightWidths = emptyList(),
                usableWidth = 1196,
                gapPx = 24,
            ),
        )
        assertEquals(
            1196 to 1196,
            OverlayHelper.computeCornerMaxWidths(
                leftWidths = listOf(0),
                rightWidths = listOf(900),
                usableWidth = 1196,
                gapPx = 24,
            ),
        )
    }

    @Test
    fun `non-colliding opposite corners both keep full budget`() {
        assertEquals(
            1196 to 1196,
            OverlayHelper.computeCornerMaxWidths(
                leftWidths = listOf(793),
                rightWidths = listOf(223),
                usableWidth = 1196,
                gapPx = 24,
            ),
        )
    }

    @Test
    fun `compact corner stays intact while wide opposite corner gets remaining budget`() {
        val (leftMax, rightMax) =
            OverlayHelper.computeCornerMaxWidths(
                leftWidths = listOf(96),
                rightWidths = listOf(1150),
                usableWidth = 1196,
                gapPx = 24,
            )
        assertEquals(96, leftMax)
        assertEquals(1076, rightMax)
        assertTrue(leftMax + 24 + rightMax <= 1196)
    }

    @Test
    fun `two wide corners split row symmetrically without overlap`() {
        val (leftMax, rightMax) =
            OverlayHelper.computeCornerMaxWidths(
                leftWidths = listOf(793),
                rightWidths = listOf(793),
                usableWidth = 1196,
                gapPx = 24,
            )
        assertEquals(586, leftMax)
        assertEquals(586, rightMax)
        assertTrue(leftMax + 24 + rightMax <= 1196)
    }
}
