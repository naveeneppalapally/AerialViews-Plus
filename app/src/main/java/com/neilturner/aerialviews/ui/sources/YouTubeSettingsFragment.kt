package com.neilturner.aerialviews.ui.sources

import android.os.Bundle
import android.util.Log
import android.view.View
import android.widget.Toast
import androidx.fragment.app.viewModels
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import androidx.preference.ListPreference
import androidx.preference.MultiSelectListPreference
import androidx.preference.Preference
import androidx.preference.PreferenceManager
import com.neilturner.aerialviews.R
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.providers.curated.CatalogSyncResult
import com.neilturner.aerialviews.providers.youtube.YouTubeFeature
import com.neilturner.aerialviews.providers.youtube.YouTubeSourceRepository
import com.neilturner.aerialviews.services.Display
import com.neilturner.aerialviews.ui.controls.MenuStateFragment
import com.neilturner.aerialviews.ui.helpers.CatalogUpdateToastHelper
import com.neilturner.aerialviews.ui.helpers.ToastHelper
import kotlinx.coroutines.launch

class YouTubeSettingsFragment : MenuStateFragment() {
    private val viewModel by viewModels<YouTubeSettingsViewModel>()
    private val sharedPreferenceListener =
        android.content.SharedPreferences.OnSharedPreferenceChangeListener { _, key ->
            if (key == YouTubeSourceRepository.KEY_ENABLED || key == YouTubeSourceRepository.KEY_MIX_WEIGHT || key == KEY_SOURCE_MODE) {
                updateMixWeightLink()
            }
            if (key == YouTubeSourceRepository.KEY_ENABLED) {
                updateRefreshPreferenceState(viewModel.catalogState.value)
                syncDisabledPreferencesFocusable()
            }
        }

    override fun onCreatePreferences(
        savedInstanceState: Bundle?,
        rootKey: String?,
    ) {
        setPreferencesFromResource(R.xml.sources_youtube_settings, rootKey)
        configureThemesPreference()
        configureQualityPreference()
        findPreference<Preference>("yt_refresh_now")?.setOnPreferenceClickListener {
            viewModel.refreshNow()
            true
        }
    }

    override fun onViewCreated(
        view: View,
        savedInstanceState: Bundle?,
    ) {
        super.onViewCreated(view, savedInstanceState)
        viewLifecycleOwner.lifecycleScope.launch {
            viewLifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) {
                viewModel.catalogState.collect { state ->
                    findPreference<Preference>("yt_cache_count")?.summary =
                        when (state) {
                            CatalogCountState.Loading -> {
                                getString(R.string.youtube_catalog_count_loading)
                            }

                            CatalogCountState.Failed -> {
                                getString(R.string.youtube_catalog_count_unavailable)
                            }

                            is CatalogCountState.Ready -> {
                                state.statistics.let { statistics ->
                                    getString(
                                        R.string.youtube_catalog_hours_summary,
                                        statistics.totalHours,
                                        statistics.totalSegments,
                                        statistics.enabledHours,
                                    )
                                }
                            }
                        }
                    updateRefreshPreferenceState(state)
                    syncDisabledPreferencesFocusable()
                }
            }
        }
        viewLifecycleOwner.lifecycleScope.launch {
            viewLifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) {
                viewModel.isRefreshing.collect { isRefreshing ->
                    updateRefreshSummary(isRefreshing)
                }
            }
        }
        viewLifecycleOwner.lifecycleScope.launch {
            viewLifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) {
                viewModel.syncEvents.collect { result ->
                    val message =
                        when (result) {
                            is CatalogSyncResult.Updated -> {
                                CatalogUpdateToastHelper.formatMessage(requireContext(), result.toNotice())
                            }

                            CatalogSyncResult.UpToDate -> {
                                getString(R.string.catalog_sync_up_to_date)
                            }

                            CatalogSyncResult.SkippedRateLimited -> {
                                null
                            }

                            is CatalogSyncResult.Failed -> {
                                getString(R.string.catalog_sync_failed)
                            }
                        }
                    if (message != null) {
                        ToastHelper.show(requireContext(), message, Toast.LENGTH_SHORT)
                    }
                }
            }
        }
    }

    override fun onStart() {
        super.onStart()
        PreferenceManager
            .getDefaultSharedPreferences(requireContext())
            .registerOnSharedPreferenceChangeListener(sharedPreferenceListener)
        updateMixWeightLink()
    }

    override fun onStop() {
        PreferenceManager
            .getDefaultSharedPreferences(requireContext())
            .unregisterOnSharedPreferenceChangeListener(sharedPreferenceListener)
        super.onStop()
    }

    private fun configureThemesPreference() {
        val themesPreference = findPreference<MultiSelectListPreference>("approved_themes") ?: return

        fun updateSummary(values: Set<String>) {
            val res = context?.resources ?: return
            if (values.isEmpty()) {
                themesPreference.summary = res.getString(R.string.youtube_categories_none_selected_hint)
                return
            }
            val entries = themesPreference.entries
            val entryValues = themesPreference.entryValues
            val selectedEntries =
                entryValues.indices.mapNotNull { index ->
                    if (entryValues[index].toString() in values) entries[index].toString() else null
                }
            themesPreference.summary =
                if (selectedEntries.size == entries.size) {
                    res.getString(R.string.all_selected)
                } else {
                    selectedEntries.joinToString(", ")
                }
        }
        updateSummary(themesPreference.values)
        themesPreference.setOnPreferenceChangeListener { _, newValue ->
            @Suppress("UNCHECKED_CAST")
            val selectedValues = (newValue as? Set<String>).orEmpty()
            if (!isCategorySelectionAllowed(selectedValues)) {
                viewLifecycleOwner.lifecycleScope.launch {
                    ToastHelper.show(
                        requireContext(),
                        getString(R.string.youtube_categories_select_at_least_one),
                        Toast.LENGTH_SHORT,
                    )
                }
                return@setOnPreferenceChangeListener false
            }
            updateSummary(selectedValues)
            true
        }
    }

    private fun configureQualityPreference() {
        val qualityPreference = findPreference<ListPreference>("yt_quality") ?: return
        // Cap the offered list by the real panel height, not the form factor:
        // treating every TV as 4K-capable showed 4K/1440p on 720p panels where
        // picking them only stalls (chip must fetch ~15-20 Mbps and decode 4x
        // the pixels for a screen that can't show them). Picking logic and
        // defaults are untouched - this only hides unplayable options.
        val panelHeight =
            runCatching { Display.get(requireContext()) }
                .mapCatching { display ->
                    (
                        display.supportedModes.map { it.height } +
                            listOfNotNull(
                                display.physicalOutput?.height,
                                display.renderOutput.height,
                            )
                    ).maxOrNull() ?: 0
                }.getOrDefault(0)
        val uhdCapable =
            panelHeight >= 2160 ||
                (
                    panelHeight >= 1080 &&
                        com.neilturner.aerialviews.providers.youtube.NewPipeHelper
                            .supportsUhdDecoding()
                )
        Log.d(TAG, "Quality list capped by panel height: ${panelHeight}p, uhdCapable=$uhdCapable")

        when {
            uhdCapable -> {
                qualityPreference.setEntries(R.array.youtube_quality_entries_uhd)
                qualityPreference.setEntryValues(R.array.youtube_quality_values_uhd)
            }

            panelHeight >= 1440 -> {
                qualityPreference.setEntries(R.array.youtube_quality_entries)
                qualityPreference.setEntryValues(R.array.youtube_quality_values)
            }

            else -> {
                qualityPreference.setEntries(R.array.youtube_quality_entries_1080p)
                qualityPreference.setEntryValues(R.array.youtube_quality_values_1080p)
            }
        }

        // Reset to highest supported value if current value is not supported by this display,
        // or if it is 720p (the old hardcoded default - Highest Available is always better)
        val supportedValues = qualityPreference.entryValues?.map { it.toString() }.orEmpty()
        val currentValue = qualityPreference.value
        if (currentValue !in supportedValues || currentValue == "720p") {
            val highestSupported = supportedValues.firstOrNull() ?: "best"
            qualityPreference.value = highestSupported
            Log.d(TAG, "Reset quality to $highestSupported (was: $currentValue, not optimal for this display)")
            // Fragment scope, not view scope: this runs in onCreatePreferences
            // before the view exists.
            lifecycleScope.launch {
                ToastHelper.show(
                    requireContext(),
                    getString(R.string.youtube_quality_reset_notice, qualityPreference.entry),
                    Toast.LENGTH_LONG,
                )
            }
        }

        qualityPreference.setOnPreferenceChangeListener { _, _ ->
            YouTubeFeature.markQualitySelectionExplicit(requireContext())
            true
        }
        qualityPreference.summaryProvider = ListPreference.SimpleSummaryProvider.getInstance()
    }

    private fun updateRefreshPreferenceState(state: CatalogCountState) {
        val refreshPreference = findPreference<Preference>("yt_refresh_now") ?: return
        val enabled = YouTubeVideoPrefs.enabled && state != CatalogCountState.Loading
        refreshPreference.isEnabled = enabled
        refreshPreference.isSelectable = enabled
    }

    private fun updateRefreshSummary(isRefreshing: Boolean) {
        val refreshPreference = findPreference<Preference>("yt_refresh_now") ?: return
        refreshPreference.summary =
            getString(
                if (isRefreshing) {
                    R.string.youtube_refresh_now_checking
                } else {
                    R.string.youtube_refresh_now_summary
                },
            )
    }

    private fun updateMixWeightLink() {
        val linkPreference = findPreference<Preference>("yt_mix_weight_link") ?: return
        // Mirrors SourcesFragment: mix level only applies in combined mode.
        val sourceMode =
            preferenceManager.sharedPreferences?.getString(KEY_SOURCE_MODE, SOURCE_MODE_COMBINED)
        if (!YouTubeVideoPrefs.enabled || sourceMode != SOURCE_MODE_COMBINED) {
            linkPreference.summary = getString(R.string.youtube_mix_weight_disabled_summary)
            return
        }
        val values = resources.getStringArray(R.array.youtube_mix_weight_values)
        val entries = resources.getStringArray(R.array.youtube_mix_weight_entries)
        val index = values.indexOf(YouTubeVideoPrefs.mixWeight).takeIf { it >= 0 } ?: 0
        val label = entries.getOrElse(index) { YouTubeVideoPrefs.mixWeight }
        linkPreference.summary = getString(R.string.youtube_mix_weight_link_summary, label)
    }

    companion object {
        private const val TAG = "YouTubeSettingsFragment"
        private const val KEY_SOURCE_MODE = "source_mode"
        private const val SOURCE_MODE_COMBINED = "combined"

        internal fun isCategorySelectionAllowed(selectedValues: Set<String>): Boolean = selectedValues.isNotEmpty()
    }
}
