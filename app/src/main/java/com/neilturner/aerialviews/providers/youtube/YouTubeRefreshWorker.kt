package com.neilturner.aerialviews.providers.youtube

import android.content.Context
import androidx.preference.PreferenceManager
import androidx.work.CoroutineWorker
import androidx.work.WorkerParameters
import com.neilturner.aerialviews.providers.curated.CatalogSyncResult
import com.neilturner.aerialviews.providers.curated.CuratedRepository
import com.neilturner.aerialviews.providers.curated.RemoteCatalogUpdater
import kotlinx.coroutines.CancellationException
import timber.log.Timber

class YouTubeRefreshWorker(
    appContext: Context,
    params: WorkerParameters,
) : CoroutineWorker(appContext, params) {
    override suspend fun doWork(): Result {
        val sharedPreferences = PreferenceManager.getDefaultSharedPreferences(applicationContext)
        if (!sharedPreferences.getBoolean(YouTubeSourceRepository.KEY_ENABLED, true)) {
            Timber.tag(TAG).i("Skipping YouTube refresh because the source is disabled")
            return Result.success()
        }

        val forceSync =
            inputData.getBoolean(KEY_FORCE_CATALOG_SYNC, false) ||
                inputData.getBoolean(KEY_FORCE_SEARCH_REFRESH, false)

        return try {
            when (val syncResult = RemoteCatalogUpdater.get(applicationContext).sync(force = forceSync)) {
                is CatalogSyncResult.Updated -> {
                    Timber.tag(TAG).i(
                        "Installed remote catalog generation=${syncResult.generation} entries=${syncResult.entries} addedVideos=${syncResult.addedVideos}",
                    )
                }

                CatalogSyncResult.UpToDate -> {
                    Timber.tag(TAG).d("Remote catalog is already up to date")
                }

                CatalogSyncResult.SkippedRateLimited -> {
                    Timber.tag(TAG).d("Skipped remote catalog sync due to rate limit")
                }

                is CatalogSyncResult.Failed -> {
                    Timber.tag(TAG).w(syncResult.cause, "Remote catalog sync failed (%s); using local snapshot", syncResult.reason)
                }
            }
            CuratedRepository.get(applicationContext).playlist()
            Result.success()
        } catch (exception: Exception) {
            if (exception is CancellationException) throw exception
            Timber.tag(TAG).e(exception, "Approved catalog refresh failed")
            Result.retry()
        }
    }

    companion object {
        private const val TAG = "YouTubeWorker"
        const val KEY_FORCE_SEARCH_REFRESH = "force_search_refresh"
        const val KEY_FORCE_CATALOG_SYNC = "force_catalog_sync"
    }
}
