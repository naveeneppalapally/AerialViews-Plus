package com.neilturner.aerialviews.services.projectivy

import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.PowerManager
import androidx.preference.PreferenceManager
import androidx.work.CoroutineWorker
import androidx.work.ExistingWorkPolicy
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import com.neilturner.aerialviews.R
import timber.log.Timber
import tv.projectivy.plugin.wallpaperprovider.api.WallpaperProviderContract
import java.util.concurrent.TimeUnit

/**
 * Triggers a Projectivy wallpaper refresh when a YouTube clip reaches its 5–8 minute
 * target playback window without requiring users to disable Projectivy's global "Ignore timer".
 */
class ProjectivyYouTubeRotationWorker(
    appContext: Context,
    params: WorkerParameters,
) : CoroutineWorker(appContext, params) {
    override suspend fun doWork(): Result {
        val prefs = PreferenceManager.getDefaultSharedPreferences(applicationContext)
        if (!prefs.getBoolean(KEY_LAST_SERVED_IS_YOUTUBE, false)) {
            return Result.success()
        }

        val powerManager = applicationContext.getSystemService(Context.POWER_SERVICE) as? PowerManager
        if (powerManager != null && !powerManager.isInteractive) {
            Timber.d("Skipping Projectivy YouTube rotation while display is non-interactive")
            return Result.success()
        }

        val pluginUuid = applicationContext.getString(R.string.plugin_uuid)
        val targets = resolveProjectivyPackages(applicationContext)
        targets.forEach { packageName ->
            val intent =
                Intent(WallpaperProviderContract.ACTION_WALLPAPER_PROVIDER_UPDATED).apply {
                    setPackage(packageName)
                    putExtra(WallpaperProviderContract.EXTRA_PROVIDER_ID, pluginUuid)
                    putExtra(
                        WallpaperProviderContract.EXTRA_UPDATE_REASON,
                        WallpaperProviderContract.UpdateReason.DATA_CHANGED,
                    )
                }
            runCatching {
                applicationContext.sendBroadcast(intent)
                Timber.i("Requested Projectivy YouTube wallpaper rotation for %s", packageName)
            }.onFailure { exception ->
                Timber.w(exception, "Failed broadcasting Projectivy rotation to %s", packageName)
            }
        }
        return Result.success()
    }

    companion object {
        const val UNIQUE_WORK_NAME = "projectivy_youtube_clip_rotation"
        const val KEY_LAST_SERVED_IS_YOUTUBE = "projectivy_last_served_is_youtube"

        internal fun launcherPackages(context: Context): List<String> =
            context.resources.getStringArray(R.array.projectivy_launcher_packages).toList()

        fun schedule(
            context: Context,
            delayMs: Long,
        ) {
            val safeDelayMs = delayMs.coerceAtLeast(ProjectivyWallpaperPlanner.MIN_YOUTUBE_ROTATION_DELAY_MS)
            val request =
                OneTimeWorkRequestBuilder<ProjectivyYouTubeRotationWorker>()
                    .setInitialDelay(safeDelayMs, TimeUnit.MILLISECONDS)
                    .build()
            WorkManager
                .getInstance(context.applicationContext)
                .enqueueUniqueWork(UNIQUE_WORK_NAME, ExistingWorkPolicy.REPLACE, request)
        }

        fun cancel(context: Context) {
            WorkManager
                .getInstance(context.applicationContext)
                .cancelUniqueWork(UNIQUE_WORK_NAME)
        }

        private fun resolveProjectivyPackages(context: Context): List<String> {
            val pm = context.packageManager
            return launcherPackages(context).filter { pkg -> isPackageInstalled(pm, pkg) }.ifEmpty {
                listOf("com.spocky.projengmenu")
            }
        }

        private fun isPackageInstalled(
            pm: PackageManager,
            packageName: String,
        ): Boolean =
            runCatching {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    pm.getPackageInfo(packageName, PackageManager.PackageInfoFlags.of(0))
                } else {
                    @Suppress("DEPRECATION")
                    pm.getPackageInfo(packageName, 0)
                }
            }.isSuccess
    }
}
