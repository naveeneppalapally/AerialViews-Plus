package com.neilturner.aerialviews.ui.controls

import androidx.preference.Preference
import androidx.preference.PreferenceGroup

/**
 * Keeps TV D-pad navigation from stalling on disabled preferences by keeping
 * `isSelectable` aligned with `isEnabled` for interactive preference rows.
 */
object PreferenceFocusHelper {
    fun collectSelectablePreferences(
        root: PreferenceGroup,
        destination: MutableSet<Preference> = LinkedHashSet(),
    ): MutableSet<Preference> {
        for (i in 0 until root.preferenceCount) {
            val child = root.getPreference(i)
            if (child is PreferenceGroup) {
                collectSelectablePreferences(child, destination)
            } else if (child.isSelectable) {
                destination.add(child)
            }
        }
        return destination
    }

    fun syncSelectability(preferences: Iterable<Preference>) {
        for (preference in preferences) {
            val shouldBeSelectable = preference.isEnabled
            if (preference.isSelectable != shouldBeSelectable) {
                preference.isSelectable = shouldBeSelectable
            }
        }
    }
}
