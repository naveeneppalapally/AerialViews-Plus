package com.neilturner.aerialviews.services.projectivy

import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Bundle
import android.os.Process
import android.util.Log
import androidx.core.content.edit
import androidx.preference.PreferenceManager
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.providers.youtube.YouTubeCacheDatabase
import com.neilturner.aerialviews.testing.LocalRangeMediaServer
import com.neilturner.aerialviews.testing.YouTubeInstrumentationFixtures
import okhttp3.Call
import okhttp3.Request
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File

@RunWith(AndroidJUnit4::class)
class ExternalWallpaperGrantTest {
    @Test
    fun launcherUidGetsExactReadGrantSeeksAndRecoversWhileOtherUidIsDenied() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val app = instrumentation.targetContext
        val resolver = app.contentResolver
        val authority = "${app.packageName}.projectivy.apple"
        val prefs = PreferenceManager.getDefaultSharedPreferences(app)
        val db = YouTubeCacheDatabase.getInstance(app)
        val directory = File(app.cacheDir, "external-apple-fixture")
        val file = LocalRangeMediaServer.copyTestAsset(instrumentation.context, directory, "curation-boundary-fixture.mp4")
        val bytes = file.readBytes()
        val offset = bytes.size - 16
        val read = Intent.FLAG_GRANT_READ_URI_PERMISSION
        val write = Intent.FLAG_GRANT_WRITE_URI_PERMISSION
        val server = LocalRangeMediaServer().start()

        fun probe(
            role: String,
            method: String,
            uri: String? = null,
        ): Bundle {
            val endpoint = Uri.parse("content://com.naveen.avtest.client.$role.probe")
            return requireNotNull(resolver.call(endpoint, method, uri, Bundle().apply { putLong("offset", offset.toLong()) }))
        }

        val issued = mutableSetOf<String>()
        try {
            YouTubeInstrumentationFixtures.resetAppState(app, db, prefs)
            prefs.edit(commit = true) {
                putStringSet("projectivy_shared_providers", setOf("apple"))
                putBoolean("projectivy_shuffle_videos", false)
            }
            requireNotNull(resolver.acquireContentProviderClient(authority)).use { client ->
                val provider = client.localContentProvider as AppleWallpaperProvider
                val saved = provider.testCalls
                provider.testCalls =
                    object : Call.Factory {
                        override fun newCall(request: Request): Call {
                            check(request.url.isHttps && request.url.host == "sylvan.apple.com")
                            return AppleWallpaperReader.client.newCall(request.newBuilder().url(server.urlFor("/fixture.mov")).build())
                        }
                    }
                try {
                    val allowed = probe("allowed", "wallpapers")
                    val uris = requireNotNull(allowed.getStringArrayList("uris"))
                    issued.addAll(uris)
                    assertTrue("The external client must receive Apple media through Binder", uris.isNotEmpty())
                    assertTrue(uris.all { it.startsWith("content://$authority/itunes-assets/") })
                    val uri = uris.first()
                    val movie = Uri.parse(uri)
                    val other = probe("other", "wallpapers")
                    assertTrue("Unapproved client got a wallpaper", requireNotNull(other.getStringArrayList("uris")).isEmpty())
                    val allowedUid = allowed.getInt("uid")
                    val otherUid = other.getInt("uid")
                    assertNotEquals(Process.myUid(), allowedUid)
                    assertNotEquals(Process.myUid(), otherUid)
                    assertNotEquals(allowedUid, otherUid)
                    assertEquals(app.packageManager.getApplicationInfo("com.naveen.avtest.client.allowed", 0).uid, allowedUid)
                    assertEquals(app.packageManager.getApplicationInfo("com.naveen.avtest.client.other", 0).uid, otherUid)
                    assertEquals(PackageManager.PERMISSION_GRANTED, app.checkUriPermission(movie, -1, allowedUid, read))
                    assertEquals(PackageManager.PERMISSION_DENIED, app.checkUriPermission(movie, -1, allowedUid, write))
                    assertEquals(PackageManager.PERMISSION_DENIED, app.checkUriPermission(movie, -1, otherUid, read))
                    assertEquals("denied", probe("other", "read", uri).getString("status"))
                    assertEquals("denied", probe("allowed", "write", uri).getString("status"))
                    assertTrue("Denied requests reached transport", server.recordedRequests().isEmpty())

                    server.registerBehavior("/fixture.mov", LocalRangeMediaServer.RouteBehavior.TruncatedFile(file, 1))
                    assertEquals("io-failed", probe("allowed", "read", uri).getString("status"))
                    server.registerFile("/fixture.mov", file)
                    val recovered = probe("allowed", "read", uri)
                    assertEquals("opened", recovered.getString("status"))
                    assertArrayEquals(bytes.copyOfRange(0, 16), recovered.getByteArray("start"))
                    assertArrayEquals(bytes.copyOfRange(offset, offset + 16), recovered.getByteArray("seek"))
                    assertEquals("denied", probe("other", "read", uri).getString("status"))
                    app.revokeUriPermission(movie, read)
                    assertEquals("denied", probe("allowed", "read", uri).getString("status"))
                    val requests = server.recordedRequests()
                    assertTrue(requests.isNotEmpty())
                    assertTrue(requests.all { it.path == "/fixture.mov" && it.rangeHeader?.startsWith("bytes=") == true })
                    Log.i("ProjectivyGrantTest", "app=${Process.myUid()} allowed=$allowedUid denied=$otherUid seek=$offset recovered=true")
                } finally {
                    provider.testCalls = saved
                }
            }
        } finally {
            issued.forEach { app.revokeUriPermission(Uri.parse(it), read) }
            YouTubeInstrumentationFixtures.resetAppState(app, db, prefs)
            server.stop()
            file.delete()
        }
    }
}
