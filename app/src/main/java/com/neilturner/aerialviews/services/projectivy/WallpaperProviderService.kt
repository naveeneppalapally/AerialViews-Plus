package com.neilturner.aerialviews.services.projectivy

import android.app.Service
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Binder
import android.os.IBinder
import android.os.Process
import com.neilturner.aerialviews.utils.DiagnosticField
import com.neilturner.aerialviews.utils.PlaybackIssue
import tv.projectivy.plugin.wallpaperprovider.api.Event
import tv.projectivy.plugin.wallpaperprovider.api.IWallpaperProviderService
import tv.projectivy.plugin.wallpaperprovider.api.Wallpaper

/**
 * Bound Service exposed to Projectivy Launcher. Delegates all state, candidate caching,
 * and prewarming to [ProjectivyWallpaperSession] so unbind/rebind cycles do not discard
 * in-memory pools or cancel in-flight YouTube resolution.
 */
class WallpaperProviderService : Service() {
    private val session: ProjectivyWallpaperSession by lazy(LazyThreadSafetyMode.NONE) {
        ProjectivyWallpaperSession.get(applicationContext)
    }

    override fun onCreate() {
        super.onCreate()
        session.ensureInitialized()
    }

    override fun onBind(intent: Intent): IBinder = binder

    private fun grantMovie(
        uri: Uri,
        launcherPackage: String,
        caller: Int,
    ): Boolean =
        try {
            val read = Intent.FLAG_GRANT_READ_URI_PERMISSION
            if (checkUriPermission(uri, -1, caller, read) != PackageManager.PERMISSION_GRANTED) {
                grantUriPermission(launcherPackage, uri, read)
            }
            true
        } catch (_: SecurityException) {
            false // Leave the other playable entries intact when Android refuses a grant.
        } catch (_: IllegalArgumentException) {
            false // The launcher may have gone away during the call.
        }

    private val binder =
        object : IWallpaperProviderService.Stub() {
            override fun getWallpapers(event: Event?): List<Wallpaper> {
                val caller = Binder.getCallingUid()
                val wallpapers = session.getWallpapers(event)
                val prefix = "content://$packageName.projectivy.apple/"
                if (caller == Process.myUid() || wallpapers.none { it.uri.startsWith(prefix) }) return wallpapers
                val token = Binder.clearCallingIdentity()
                try {
                    val packages = packageManager.getPackagesForUid(caller).orEmpty()
                    val trusted = ProjectivyYouTubeRotationWorker.launcherPackages(this@WallpaperProviderService)
                    val launchers = packages.filter { it in trusted }
                    return wallpapers.filter { wallpaper ->
                        !wallpaper.uri.startsWith(prefix) ||
                            launchers.any { grantMovie(Uri.parse(wallpaper.uri), it, caller) }.also { granted ->
                                // Unknown callers are intentionally excluded; absence of a grant is not itself a failure.
                                if (!granted && launchers.isNotEmpty()) {
                                    PlaybackIssue.PROJECTIVY_DELIVERY.report(DiagnosticField.REASON to WallpaperReason.URI_GRANT_FAILED)
                                }
                            }
                    }
                } finally {
                    Binder.restoreCallingIdentity(token)
                }
            }

            override fun getPreferences(): String? = null

            override fun setPreferences(params: String?) {
            }
        }
}
