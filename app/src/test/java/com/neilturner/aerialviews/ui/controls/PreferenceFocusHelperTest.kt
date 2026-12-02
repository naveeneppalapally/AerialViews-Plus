package com.neilturner.aerialviews.ui.controls

import androidx.preference.Preference
import androidx.preference.PreferenceCategory
import androidx.preference.PreferenceScreen
import io.mockk.every
import io.mockk.mockk
import io.mockk.verify
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test

class PreferenceFocusHelperTest {
    @Test
    fun `collects only initially selectable non-group preferences`() {
        val selectablePref = mockPreference(key = "yt_mix_weight", isSelectable = true, isEnabled = false)
        val staticNoticePref = mockPreference(key = "yt_cache_count", isSelectable = false, isEnabled = true)
        val category = mockk<PreferenceCategory>(relaxed = true)
        every { category.preferenceCount } returns 2
        every { category.getPreference(0) } returns selectablePref
        every { category.getPreference(1) } returns staticNoticePref

        val screen = mockk<PreferenceScreen>(relaxed = true)
        every { screen.preferenceCount } returns 1
        every { screen.getPreference(0) } returns category

        val collected = PreferenceFocusHelper.collectSelectablePreferences(screen)

        assertEquals(setOf(selectablePref), collected)
    }

    @Test
    fun `syncSelectability disables focus on disabled preferences and restores when enabled`() {
        val mixWeightPref = mockPreference(key = "yt_mix_weight", isSelectable = true, isEnabled = false)
        val qualityPref = mockPreference(key = "yt_quality", isSelectable = false, isEnabled = true)

        PreferenceFocusHelper.syncSelectability(listOf(mixWeightPref, qualityPref))

        verify { mixWeightPref.isSelectable = false }
        verify { qualityPref.isSelectable = true }
    }

    private fun mockPreference(
        key: String,
        isSelectable: Boolean,
        isEnabled: Boolean,
    ): Preference {
        val pref = mockk<Preference>(relaxed = true)
        every { pref.key } returns key
        every { pref.isSelectable } returns isSelectable
        every { pref.isEnabled } returns isEnabled
        return pref
    }
}
