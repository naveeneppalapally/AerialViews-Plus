package com.neilturner.aerialviews.services.projectivy

import android.net.Uri
import android.os.CancellationSignal
import android.os.OperationCanceledException
import android.system.ErrnoException
import android.system.Os
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.filters.SdkSuppress
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.R
import com.neilturner.aerialviews.data.network.JsonHelper
import com.neilturner.aerialviews.models.videos.Apple2018Videos
import com.neilturner.aerialviews.testing.LocalRangeMediaServer
import kotlinx.coroutines.runBlocking
import okhttp3.Call
import okhttp3.Request
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.FileNotFoundException
import java.io.IOException
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

@RunWith(AndroidJUnit4::class)
@SdkSuppress(minSdkVersion = 26)
class AppleWallpaperProviderTest {
    @Test
    fun realContentResolverServesOnlyBundledMoviesAndRecoversAfterAnInterruptedRead() {
        val instr = InstrumentationRegistry.getInstrumentation()
        val context = instr.targetContext
        val resolver = context.contentResolver
        val authority = "${context.packageName}.projectivy.apple"
        val info = requireNotNull(context.packageManager.resolveContentProvider(authority, 0))
        assertFalse(info.exported)
        assertTrue(info.grantUriPermissions)
        val movie =
            runBlocking {
                JsonHelper
                    .parseJson<Apple2018Videos>(context, R.raw.tvos26)
                    .assets
                    .orEmpty()
                    .firstNotNullOf { it.video1080h264 }
            }
        val uri = Uri.parse(requireNotNull(AppleWallpaperAsset.wallpaper(movie, authority, true)))
        val dir = java.io.File(context.cacheDir, "apple-relay-fixture")
        val file = LocalRangeMediaServer.copyTestAsset(instr.context, dir, "curation-boundary-fixture.mp4")
        val bytes = file.readBytes()
        val server = LocalRangeMediaServer().start()
        try {
            requireNotNull(resolver.acquireContentProviderClient(authority)).use { client ->
                val provider = client.localContentProvider as AppleWallpaperProvider
                val original = provider.testCalls
                provider.testCalls =
                    object : Call.Factory {
                        override fun newCall(request: Request): Call {
                            check(request.url.toString() == movie)
                            return AppleWallpaperReader.client.newCall(request.newBuilder().url(server.urlFor("/movie")).build())
                        }
                    }
                try {
                    assertEquals("video/quicktime", resolver.getType(uri))
                    check(runCatching { resolver.openFileDescriptor(uri, "rw")?.close() }.exceptionOrNull() is FileNotFoundException)
                    val forged = Uri.parse("content://$authority/itunes-assets/Aerials/unlisted.mov")
                    check(runCatching { resolver.openFileDescriptor(forged, "r")?.close() }.exceptionOrNull() is FileNotFoundException)
                    val cancelled = CancellationSignal().apply { cancel() }
                    check(
                        runCatching {
                            resolver
                                .openFileDescriptor(
                                    uri,
                                    "r",
                                    cancelled,
                                )?.close()
                        }.exceptionOrNull() is OperationCanceledException,
                    )
                    assertTrue(server.recordedRequests().isEmpty())

                    fun read(
                        position: Long,
                        count: Int = 16,
                    ): ByteArray =
                        requireNotNull(resolver.openFileDescriptor(uri, "r")).use { descriptor ->
                            val data = ByteArray(count)
                            assertEquals(data.size, Os.pread(descriptor.fileDescriptor, data, 0, data.size, position))
                            data
                        }
                    server.registerBehavior("/movie", LocalRangeMediaServer.RouteBehavior.TruncatedFile(file, 31))
                    val failure = runCatching { read(0, 64) }.exceptionOrNull()
                    assertTrue("Truncated media must not look playable: $failure", failure is IOException || failure is ErrnoException)
                    server.registerFile("/movie", file)
                    val workers = Executors.newFixedThreadPool(2)
                    try {
                        val end = bytes.size - 16
                        val first = workers.submit<ByteArray> { read(0) }
                        val last = workers.submit<ByteArray> { read(end.toLong()) }
                        assertArrayEquals(bytes.copyOfRange(0, 16), first.get(15, TimeUnit.SECONDS))
                        assertArrayEquals(bytes.copyOfRange(end, bytes.size), last.get(15, TimeUnit.SECONDS))
                    } finally {
                        workers.shutdownNow()
                    }
                    assertTrue(server.recordedRequests().all { it.path == "/movie" && it.rangeHeader?.startsWith("bytes=") == true })
                } finally {
                    provider.testCalls = original
                }
            }
        } finally {
            server.stop()
            file.delete()
        }
    }
}
