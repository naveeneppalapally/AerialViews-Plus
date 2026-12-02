package com.neilturner.aerialviews.ui.sources

import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.DisplayName
import org.junit.jupiter.api.Test

class YouTubeSettingsFragmentTest {
    @Test
    @DisplayName("Rejects empty YouTube category selection and allows at least one")
    fun validatesCategorySelectionNotEmpty() {
        assertFalse(YouTubeSettingsFragment.isCategorySelectionAllowed(emptySet()))
        assertTrue(YouTubeSettingsFragment.isCategorySelectionAllowed(setOf("NATURE")))
        assertTrue(YouTubeSettingsFragment.isCategorySelectionAllowed(setOf("FOREST", "DRONE", "WEATHER")))
    }
}
