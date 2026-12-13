package com.neilturner.aerialviews.providers.curated

import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.os.IBinder
import androidx.preference.PreferenceManager
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.providers.ProviderFetchResult
import com.neilturner.aerialviews.providers.youtube.YouTubeCacheDatabase
import com.neilturner.aerialviews.providers.youtube.YouTubeMediaProvider
import com.neilturner.aerialviews.services.projectivy.WallpaperProviderService
import com.neilturner.aerialviews.testing.YouTubeInstrumentationFixtures
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import tv.projectivy.plugin.wallpaperprovider.api.IWallpaperProviderService
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

// Search/cache fixtures cannot become catalog entries. Projectivy gets catalog streams.
@RunWith(AndroidJUnit4::class)
class CuratedMigrationGuardTest {
    @Test fun unreviewedLegacySearchRowsCannotPopulatePristinePlaylist() =
        runBlocking<Unit> {
            val context = InstrumentationRegistry.getInstrumentation().targetContext
            val prefs = PreferenceManager.getDefaultSharedPreferences(context)
            val old = YouTubeCacheDatabase.getInstance(context)
            YouTubeInstrumentationFixtures.resetAppState(context, old, prefs)
            try {
                YouTubeInstrumentationFixtures.seedPlayableYouTubeCache(old, 2)
                YouTubeInstrumentationFixtures.configureYouTubeOnlyPlayback(context, prefs)
                val result = YouTubeMediaProvider(context).fetch()
                assertTrue(result is ProviderFetchResult.Success)
                assertTrue(
                    (result as ProviderFetchResult.Success).media.none {
                        it.metadata.exif.description
                            ?.startsWith("playable") == true
                    },
                )
                assertTrue(old.youtubeCacheDao().getAll().size == 2)
            } finally {
                YouTubeInstrumentationFixtures.resetAppState(context, old, prefs)
            }
        }

    @Test fun projectivyDeliversYouTubeCatalogStreamsWithExplicitBounds() {
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val prefs = PreferenceManager.getDefaultSharedPreferences(context)
        val old = YouTubeCacheDatabase.getInstance(context)
        YouTubeInstrumentationFixtures.resetAppState(context, old, prefs)
        val ready = CountDownLatch(1)
        var service: IWallpaperProviderService? = null
        val connection =
            object : ServiceConnection {
                override fun onServiceConnected(
                    name: ComponentName?,
                    binder: IBinder?,
                ) {
                    service = IWallpaperProviderService.Stub.asInterface(binder)
                    ready.countDown()
                }

                override fun onServiceDisconnected(name: ComponentName?) {
                    service = null
                }
            }
        var bound = false
        try {
            runBlocking { CuratedDatabase.get(context).clearAllTables() }
            StreamingCatalogFixtures.install(
                context,
                listOf(
                    StreamingCatalogFixtures.row("project0001", 77000, 482000, "NATURE"),
                    StreamingCatalogFixtures.row("project0002", 77000, 482000, "NATURE"),
                ),
            )
            YouTubeInstrumentationFixtures.seedProjectivyYouTubeCache(old, 2, videoIdPrefix = "project")
            YouTubeInstrumentationFixtures.configureProjectivyForYouTubeOnly(context, prefs)
            bound = context.bindService(Intent(context, WallpaperProviderService::class.java), connection, Context.BIND_AUTO_CREATE)
            assertTrue(bound && ready.await(10, TimeUnit.SECONDS))
            val wallpapers = requireNotNull(service).getWallpapers(null)
            assertTrue("No YouTube wallpapers delivered", wallpapers.isNotEmpty())
            assertTrue(
                wallpapers.all {
                    val fragment = it.uri.substringAfter('#', "")
                    it.uri.contains("googlevideo.com") &&
                        fragment.split('&').any { param ->
                            param == "t=77,482" || param == "t=77.0,482.0"
                        }
                },
            )
        } finally {
            if (bound) context.unbindService(connection)
            context.stopService(Intent(context, WallpaperProviderService::class.java))
            StreamingCatalogFixtures.remove(context)
            runBlocking { CuratedDatabase.get(context).clearAllTables() }
            YouTubeInstrumentationFixtures.resetAppState(context, old, prefs)
        }
    }
}
