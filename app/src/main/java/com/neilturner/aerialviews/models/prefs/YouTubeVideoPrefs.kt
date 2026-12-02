package com.neilturner.aerialviews.models.prefs

import com.chibatching.kotpref.KotprefModel
import com.neilturner.aerialviews.providers.curated.FootagePolicy
import com.neilturner.aerialviews.providers.curated.RemoteCatalogUpdater
import com.neilturner.aerialviews.providers.youtube.YouTubeSourceRepository

object YouTubeVideoPrefs : KotprefModel() {
    override val kotprefName = "${context.packageName}_preferences"

    var approvedOnly by booleanPref(false, "yt_approved_only")
    val approvedThemes by stringSetPref(YouTubeSourceRepository.KEY_APPROVED_THEMES) {
        FootagePolicy.themes
    }
    var strictNoRepeat by booleanPref(false, "yt_strict_no_repeat")
    var catalogUrl by stringPref(RemoteCatalogUpdater.DEFAULT_CATALOG_BASE_URL, "yt_catalog_url")
    var enabled by booleanPref(true, "yt_enabled")
    var quality by stringPref(YouTubeSourceRepository.DEFAULT_QUALITY, YouTubeSourceRepository.KEY_QUALITY)
    var hdrMode by stringPref(YouTubeSourceRepository.DEFAULT_HDR_MODE, YouTubeSourceRepository.KEY_HDR_MODE)
    var mixWeight by stringPref(YouTubeSourceRepository.DEFAULT_MIX_WEIGHT, YouTubeSourceRepository.KEY_MIX_WEIGHT)
    var shuffle by booleanPref(YouTubeSourceRepository.DEFAULT_SHUFFLE, YouTubeSourceRepository.KEY_SHUFFLE)
    var playbackLengthMode by stringPref("segment", "yt_playback_length_mode")
    var playbackMaxMinutesStr by stringPref("8", "yt_playback_max_minutes")
    var playbackMaxMinutes: Int
        get() = playbackMaxMinutesStr.toIntOrNull()?.coerceAtLeast(1) ?: 8
        set(value) {
            playbackMaxMinutesStr = value.coerceAtLeast(1).toString()
        }

    fun setApprovedThemes(values: Set<String>) {
        preferences.edit().putStringSet(YouTubeSourceRepository.KEY_APPROVED_THEMES, values).commit()
    }

    /**
     * Explicit behavior-only hash for playlist-cache invalidation. A blanket
     * prefix hash is wrong here: yt_ keys include volatile state (count,
     * play history, last-search timestamp) that changes on every refresh and
     * would invalidate the cache constantly.
     */
    fun settingsHash(): String =
        listOf(
            enabled,
            approvedThemes.sorted().joinToString(","),
            approvedOnly,
            strictNoRepeat,
            quality,
            hdrMode,
            GeneralPrefs.shuffleVideos,
            mixWeight,
            playbackLengthMode,
            playbackMaxMinutesStr,
        ).joinToString("|").hashCode().toString()
}
