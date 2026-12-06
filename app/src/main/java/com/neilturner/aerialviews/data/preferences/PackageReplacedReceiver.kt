package com.neilturner.aerialviews.data.preferences

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import com.neilturner.aerialviews.utils.UpdateCheckerHelper
import timber.log.Timber

class PackageReplacedReceiver : BroadcastReceiver() {
    override fun onReceive(
        context: Context,
        intent: Intent,
    ) {
        // Is called when the package is replaced
        // Is NOT called on first install!
        if (intent.action == Intent.ACTION_MY_PACKAGE_REPLACED) {
            val migration = MigrationHelper(context)
            migration.upgradeSettings()
            runCatching {
                UpdateCheckerHelper.cleanupInstalledUpdateDownload(context)
            }.onFailure { exception ->
                Timber.w(exception, "Failed cleaning up installed update download after package replacement")
            }
        }
    }
}
