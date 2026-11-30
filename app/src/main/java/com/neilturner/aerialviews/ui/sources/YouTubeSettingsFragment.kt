package com.neilturner.aerialviews.ui.sources

import android.os.Bundle
import android.util.Log
import android.view.View
import android.widget.Toast
import androidx.fragment.app.viewModels
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import androidx.preference.PreferenceManager
import androidx.preference.ListPreference
import androidx.preference.Preference
import com.neilturner.aerialviews.R
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.providers.curated.CatalogSyncResult
import com.neilturner.aerialviews.providers.youtube.YouTubeFeature
import com.neilturner.aerialviews.providers.youtube.YouTubeSourceRepository
import com.neilturner.aerialviews.services.Display
import com.neilturner.aerialviews.ui.controls.MenuStateFragment
import com.neilturner.aerialviews.ui.helpers.ToastHelper
import kotlinx.coroutines.launch

class YouTubeSettingsFragment : MenuStateFragment() {
    private val viewModel by viewModels<YouTubeSettingsViewModel>()
    private val sharedPreferenceListener =
        android.content.SharedPreferences.OnSharedPreferenceChangeListener { _, key ->
            if (key == YouTubeSourceRepository.KEY_ENABLED || key == YouTubeSourceRepository.KEY_MIX_WEIGHT || key == KEY_SOURCE_MODE) {
                updateMixWeightLink()
            }
        }

    override fun onCreatePreferences(savedInstanceState: Bundle?, rootKey: String?) {
        setPreferencesFromResource(R.xml.sources_youtube_settings, rootKey)
        configureQualityPreference()
        configurePlaybackLengthPreferences()
        findPreference<Preference>("yt_refresh_now")?.setOnPreferenceClickListener {
            viewModel.refreshNow()
            true
        }
        // SwitchPreference persists all eight bindings. CatalogChanges observes committed values.
    }

    override fun onViewCreated(view: View, savedInstanceState: Bundle?) {
        super.onViewCreated(view, savedInstanceState)
        viewLifecycleOwner.lifecycleScope.launch {
            viewLifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) {
                viewModel.catalogState.collect { state ->
                    findPreference<Preference>("yt_cache_count")?.summary = when (state) {
                        CatalogCountState.Loading -> getString(R.string.youtube_catalog_count_loading)
                        CatalogCountState.Failed -> getString(R.string.youtube_catalog_count_unavailable)
                        is CatalogCountState.Ready -> state.statistics.let { statistics ->
                            getString(R.string.youtube_catalog_hours_summary, statistics.totalHours,
                                statistics.totalSegments, statistics.enabledHours)
                        }
                    }
                    findPreference<Preference>("yt_review_count")?.summary = when (state) {
                        is CatalogCountState.Ready -> state.statistics.let { counts ->
                            getString(R.string.catalog_review_counts, counts.verifiedMs / 3_600_000.0,
                                (counts.totalMs - counts.verifiedMs) / 3_600_000.0, counts.unseenMs / 3_600_000.0)
                        }
                        CatalogCountState.Failed -> getString(R.string.youtube_catalog_count_unavailable)
                        CatalogCountState.Loading -> getString(R.string.youtube_catalog_count_loading)
                    }
                    findPreference<Preference>("yt_refresh_now")?.isEnabled =
                        YouTubeVideoPrefs.enabled && state != CatalogCountState.Loading
                }
            }
        }
        viewLifecycleOwner.lifecycleScope.launch {
            viewLifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) {
                viewModel.syncEvents.collect { result ->
                    val message = when (result) {
                        is CatalogSyncResult.Updated ->
                            getString(R.string.catalog_sync_updated, result.entries)
                        CatalogSyncResult.UpToDate ->
                            getString(R.string.catalog_sync_up_to_date)
                        CatalogSyncResult.SkippedRateLimited -> null
                        is CatalogSyncResult.Failed ->
                            getString(R.string.catalog_sync_failed)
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
        PreferenceManager.getDefaultSharedPreferences(requireContext())
            .registerOnSharedPreferenceChangeListener(sharedPreferenceListener)
        updateMixWeightLink()
    }

    override fun onStop() {
        PreferenceManager.getDefaultSharedPreferences(requireContext())
            .unregisterOnSharedPreferenceChangeListener(sharedPreferenceListener)
        super.onStop()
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
        Log.d(TAG, "Quality list capped by panel height: ${panelHeight}p")

        when {
            panelHeight >= 2160 -> {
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

    private fun configurePlaybackLengthPreferences() {
        val modePreference = findPreference<ListPreference>("yt_playback_length_mode")
        val maxMinutesPreference = findPreference<ListPreference>("yt_playback_max_minutes")
        modePreference?.summaryProvider = ListPreference.SimpleSummaryProvider.getInstance()

        fun applyMaxMinutesState(mode: String?) {
            val useFullPlayback = mode?.trim()?.equals("full", ignoreCase = true) == true
            maxMinutesPreference ?: return
            maxMinutesPreference.isEnabled = !useFullPlayback
            if (useFullPlayback) {
                maxMinutesPreference.summaryProvider = null
                maxMinutesPreference.summary = getString(R.string.youtube_playback_max_minutes_disabled_summary)
            } else {
                maxMinutesPreference.summaryProvider = ListPreference.SimpleSummaryProvider.getInstance()
            }
        }

        applyMaxMinutesState(modePreference?.value)
        modePreference?.setOnPreferenceChangeListener { _, newValue ->
            val mode = (newValue as? String).orEmpty()
            applyMaxMinutesState(mode)
            true
        }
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
    }
}
