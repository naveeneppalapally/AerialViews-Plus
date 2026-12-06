package com.neilturner.aerialviews.services.projectivy

import android.app.Service
import android.content.Intent
import android.os.IBinder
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

    private val binder =
        object : IWallpaperProviderService.Stub() {
            override fun getWallpapers(event: Event?): List<Wallpaper> = session.getWallpapers(event)

            override fun getPreferences(): String? = null

            override fun setPreferences(params: String?) {
            }
        }
}
