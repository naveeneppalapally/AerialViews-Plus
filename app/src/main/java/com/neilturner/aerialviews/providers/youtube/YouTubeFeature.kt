package com.neilturner.aerialviews.providers.youtube

import android.content.Context
import android.content.SharedPreferences
import android.hardware.display.DisplayManager
import android.util.Log
import androidx.annotation.OptIn
import androidx.core.content.edit
import androidx.media3.common.util.UnstableApi
import androidx.media3.common.util.Util
import androidx.preference.PreferenceManager
import androidx.work.Constraints
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import com.neilturner.aerialviews.models.prefs.AmazonVideoPrefs
import com.neilturner.aerialviews.models.prefs.AppleVideoPrefs
import com.neilturner.aerialviews.models.prefs.Comm1VideoPrefs
import com.neilturner.aerialviews.models.prefs.Comm2VideoPrefs
import com.neilturner.aerialviews.models.prefs.CustomFeedPrefs
import com.neilturner.aerialviews.models.prefs.ImmichMediaPrefs
import com.neilturner.aerialviews.models.prefs.LocalMediaPrefs
import com.neilturner.aerialviews.models.prefs.NCMemoriesMediaPrefs
import com.neilturner.aerialviews.models.prefs.SambaMediaPrefs
import com.neilturner.aerialviews.models.prefs.SambaMediaPrefs2
import com.neilturner.aerialviews.models.prefs.WebDavMediaPrefs
import com.neilturner.aerialviews.models.prefs.WebDavMediaPrefs2
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.providers.curated.CatalogCategory
import com.neilturner.aerialviews.providers.curated.FootagePolicy
import java.util.concurrent.TimeUnit

object YouTubeFeature {
    const val DAILY_REFRESH_WORK_NAME = "youtube_daily_refresh"
    const val STREAM_REFRESH_WORK_NAME = "youtube_stream_refresh"
    const val STARTUP_REFRESH_WORK_NAME = "youtube_startup_refresh"
    const val ON_DEMAND_REFRESH_WORK_NAME = "youtube_on_demand_refresh"
    const val CATALOG_SYNC_WORK_NAME = "youtube_catalog_periodic_sync"

    @Volatile
    private var repository: YouTubeSourceRepository? = null
    private var initialized = false

    @Volatile
    internal var testStreamExtractorOverride: StreamExtractor? = null

    fun isInitialized() = initialized

    internal fun resetTestState() {
        synchronized(this) {
            repository = null
            initialized = false
            testStreamExtractorOverride = null
        }
    }

    fun initialize(context: Context) {
        if (initialized) return
        initialized = true
        val appContext = context.applicationContext
        initializePreferences(appContext)
        YouTubeThrottling.init(PreferenceManager.getDefaultSharedPreferences(appContext))
        NewPipeHelper.init()
        scheduleAutomaticRefresh(appContext)
    }

    fun repository(context: Context): YouTubeSourceRepository {
        val appContext = context.applicationContext
        return repository
            ?: synchronized(this) {
                repository
                    ?: YouTubeSourceRepository(
                        context = appContext,
                        cacheDao = YouTubeCacheDatabase.getInstance(appContext).youtubeCacheDao(),
                        watchHistoryDao = YouTubeCacheDatabase.getInstance(appContext).youtubeWatchHistoryDao(),
                        sharedPreferences = PreferenceManager.getDefaultSharedPreferences(appContext),
                    ).also { repository = it }
            }
    }

    fun requestImmediateRefresh(
        context: Context,
        policy: ExistingWorkPolicy = ExistingWorkPolicy.REPLACE,
    ) {
        val request =
            OneTimeWorkRequestBuilder<YouTubeRefreshWorker>()
                .addTag(ON_DEMAND_REFRESH_WORK_NAME)
                .build()
        WorkManager
            .getInstance(
                context.applicationContext,
            ).enqueueUniqueWork(ON_DEMAND_REFRESH_WORK_NAME, policy, request)
    }

    fun markQualitySelectionExplicit(context: Context) {
        PreferenceManager.getDefaultSharedPreferences(context.applicationContext).edit {
            putBoolean(KEY_QUALITY_USER_SELECTED, true)
        }
    }

    fun isOnlyYouTubeSourceEnabled(): Boolean =
        YouTubeVideoPrefs.enabled &&
            !AppleVideoPrefs.enabled &&
            !AmazonVideoPrefs.enabled &&
            !Comm1VideoPrefs.enabled &&
            !Comm2VideoPrefs.enabled &&
            !LocalMediaPrefs.enabled &&
            !SambaMediaPrefs.enabled &&
            !SambaMediaPrefs2.enabled &&
            !WebDavMediaPrefs.enabled &&
            !WebDavMediaPrefs2.enabled &&
            !ImmichMediaPrefs.enabled &&
            !NCMemoriesMediaPrefs.enabled &&
            !CustomFeedPrefs.enabled

    private fun scheduleAutomaticRefresh(context: Context) {
        val workManager = WorkManager.getInstance(context)
        // Retire device discovery scheduled by earlier installs. Stream extraction stays on demand.
        listOf(DAILY_REFRESH_WORK_NAME, STREAM_REFRESH_WORK_NAME, STARTUP_REFRESH_WORK_NAME)
            .forEach { workManager.cancelUniqueWork(it) }

        val periodicCatalogSync =
            PeriodicWorkRequestBuilder<YouTubeRefreshWorker>(6, TimeUnit.HOURS)
                .setConstraints(
                    Constraints
                        .Builder()
                        .setRequiredNetworkType(NetworkType.CONNECTED)
                        .build(),
                ).addTag(CATALOG_SYNC_WORK_NAME)
                .build()
        workManager.enqueueUniquePeriodicWork(
            CATALOG_SYNC_WORK_NAME,
            ExistingPeriodicWorkPolicy.KEEP,
            periodicCatalogSync,
        )
        requestImmediateRefresh(context, ExistingWorkPolicy.KEEP)
    }

    private fun initializePreferences(context: Context) {
        val prefs = PreferenceManager.getDefaultSharedPreferences(context)
        val hasInitializedQuality = prefs.getBoolean(KEY_QUALITY_INITIALIZED, false)
        val configuredQuality = prefs.getString(YouTubeSourceRepository.KEY_QUALITY, null)?.trim()
        val userSelectedQuality = prefs.getBoolean(KEY_QUALITY_USER_SELECTED, false)
        val displayHeight = maxDisplayHeight(context)
        val uhdDecoding = displayHeight >= FULL_HD_HEIGHT && NewPipeHelper.supportsUhdDecoding()
        val deviceDefaultQuality = defaultQualityForDisplay(displayHeight, uhdDecoding)
        val resolvedQuality =
            when {
                configuredQuality.isNullOrBlank() -> deviceDefaultQuality
                configuredQuality.equals("4k", ignoreCase = true) -> UHD_QUALITY
                !userSelectedQuality -> deviceDefaultQuality
                else -> configuredQuality
            }

        Log.i(
            TAG,
            "YouTube quality init: displayHeight=${displayHeight}p uhdDecoding=$uhdDecoding configured=$configuredQuality userSelected=$userSelectedQuality resolved=$resolvedQuality",
        )

        if (!hasInitializedQuality || resolvedQuality != configuredQuality) {
            prefs.edit {
                putString(YouTubeSourceRepository.KEY_QUALITY, resolvedQuality)
                putBoolean(KEY_QUALITY_INITIALIZED, true)
            }
        }

        if (!prefs.contains(YouTubeSourceRepository.KEY_ENABLED)) {
            prefs.edit {
                putBoolean(YouTubeSourceRepository.KEY_ENABLED, true)
            }
        }

        if (!prefs.contains(YouTubeSourceRepository.KEY_MIX_WEIGHT)) {
            prefs.edit {
                putString(YouTubeSourceRepository.KEY_MIX_WEIGHT, YouTubeSourceRepository.DEFAULT_MIX_WEIGHT)
            }
        }

        if (!prefs.contains(YouTubeSourceRepository.KEY_APPROVED_THEMES)) {
            prefs.edit {
                putStringSet(YouTubeSourceRepository.KEY_APPROVED_THEMES, migratedApprovedThemes(prefs))
            }
        }
    }

    private fun migratedApprovedThemes(prefs: SharedPreferences): Set<String> {
        val fromCategories =
            buildSet {
                for (category in CatalogCategory.entries) {
                    if (prefs.getBoolean(category.preferenceKey, true)) addAll(category.tags)
                }
            }.let { selected ->
                if (selected.size == FootagePolicy.themes.size - 1) FootagePolicy.themes else selected
            }
        val legacyTheme = prefs.getString("approved_theme", "ALL") ?: "ALL"
        return if (legacyTheme == "ALL") fromCategories else fromCategories.intersect(setOf(legacyTheme))
    }

    internal fun defaultQualityForDisplay(
        displayHeight: Int,
        supportsUhdDecoding: Boolean = false,
    ): String =
        when {
            displayHeight >= UHD_HEIGHT -> UHD_QUALITY

            displayHeight >= QHD_HEIGHT -> QHD_QUALITY

            // 4K boxes on 1080p TVs default to 1440p for sharper supersampled
            // bitrates without 4K's heavy bandwidth/decode load; 4K remains
            // selectable manually in settings. 720p/768p TVs stay on 1080p.
            displayHeight >= FULL_HD_HEIGHT && supportsUhdDecoding -> QHD_QUALITY

            // 720p-and-below screens still default to 1080p: native 720p
            // YouTube renditions are low-bitrate and look soft; 1080p
            // downscaled is visibly better and always available.
            else -> FULL_HD_QUALITY
        }

    @OptIn(UnstableApi::class)
    private fun maxDisplayHeight(context: Context): Int {
        val displayManager = context.getSystemService(Context.DISPLAY_SERVICE) as? DisplayManager ?: return FULL_HD_HEIGHT
        return displayManager.displays
            .flatMap { display ->
                buildList {
                    runCatching { Util.getCurrentDisplayModeSize(context, display).y }.getOrNull()?.let(::add)
                    display.mode?.physicalHeight?.let(::add)
                    addAll(display.supportedModes.map { mode -> mode.physicalHeight })
                }
            }.maxOrNull()
            ?: FULL_HD_HEIGHT
    }

    private const val KEY_QUALITY_INITIALIZED = "yt_quality_initialized"
    private const val KEY_QUALITY_USER_SELECTED = "yt_quality_user_selected"
    private const val TAG = "YouTubeFeature"
    private const val UHD_QUALITY = "2160p"
    private const val QHD_QUALITY = "1440p"
    private const val FULL_HD_QUALITY = "1080p"
    private const val HD_QUALITY = "720p"
    private const val UHD_HEIGHT = 2160
    private const val QHD_HEIGHT = 1440
    private const val FULL_HD_HEIGHT = 1080
}
