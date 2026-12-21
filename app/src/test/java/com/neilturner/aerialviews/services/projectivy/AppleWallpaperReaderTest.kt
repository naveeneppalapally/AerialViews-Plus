package com.neilturner.aerialviews.services.projectivy

import okhttp3.ResponseBody.Companion.asResponseBody
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okio.Buffer
import okio.ForwardingSource
import okio.buffer
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertArrayEquals
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import java.io.IOException
import java.net.InetAddress
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

internal class AppleWallpaperReaderTest {
    private lateinit var server: MockWebServer
    private lateinit var reader: AppleWallpaperReader

    @BeforeEach
    fun setUp() {
        server = MockWebServer().apply { start(InetAddress.getByName("127.0.0.1"), 0) }
        reader = AppleWallpaperReader(server.url("/fixture.mov"), AppleWallpaperReader.client)
    }

    @AfterEach
    fun tearDown() {
        reader.close()
        server.shutdown()
    }

    @Test
    fun canonicalCatalogMoviesAloneMapToPrivateContentUris() {
        val authority = "test.package.projectivy.apple"
        val movie = "https://sylvan.apple.com/itunes-assets/Aerials/test.mov"
        val catalog = setOf(movie)
        val content = "content://$authority/itunes-assets/Aerials/test.mov"
        assertEquals(content, AppleWallpaperAsset.wallpaper(movie, authority, true))
        assertEquals(content, AppleWallpaperAsset.wallpaper(movie.replace("https:", "http:"), authority, true))
        assertEquals(movie, AppleWallpaperAsset.wallpaper(movie, authority, false))
        assertEquals(movie, AppleWallpaperAsset.resolve(content, authority, catalog))
        listOf(
            content.replace(authority, "other.package"),
            content.replace("test.mov", "unknown.mov"),
            content.replace("test.mov", "%2e%2e/test.mov"),
            "$content?target=https://example.org",
            "$content#fragment",
        ).forEach { assertNull(AppleWallpaperAsset.resolve(it, authority, catalog), it) }
        assertNull(AppleWallpaperAsset.wallpaper(movie.replace("apple.com", "apple.com.example"), authority, true))
    }

    @Test
    fun readsAcrossServerBoundariesAndReopensAtTheRequestedSeek() {
        val window = 256 * 1024
        val bytes = ByteArray(window + 7) { (it % 251).toByte() }
        enqueue(0, window - 1, bytes)
        enqueue(window - 5, window - 1, bytes)
        enqueue(window, bytes.lastIndex, bytes)
        assertEquals(bytes.size.toLong(), reader.size())
        assertEquals("bytes=0-", server.takeRequest(2, TimeUnit.SECONDS)?.getHeader("Range"))
        val output = ByteArray(12)
        assertEquals(12, reader.read(window.toLong() - 5, 12, output))
        assertArrayEquals(bytes.copyOfRange(window - 5, bytes.size), output)
        assertEquals(0, reader.read(bytes.size.toLong(), 1, output))
        assertThrows(IOException::class.java) { reader.read(-1, 1, output) }
        assertThrows(IOException::class.java) { reader.read(0, 255, output) }
        assertEquals("bytes=262139-", server.takeRequest(2, TimeUnit.SECONDS)?.getHeader("Range"))
        assertEquals("bytes=262144-", server.takeRequest(2, TimeUnit.SECONDS)?.getHeader("Range"))
        assertEquals(3, server.requestCount)
    }

    @Test
    fun sequentialFourMiBOfMediaUseOneRequest() {
        val bytes = ByteArray(4 * 1024 * 1024) { (it % 251).toByte() }
        enqueue(0, bytes.lastIndex, bytes)
        assertEquals(bytes.size.toLong(), reader.size())
        val page = ByteArray(64 * 1024)
        for (offset in bytes.indices step page.size) {
            assertEquals(page.size, reader.read(offset.toLong(), page.size, page))
            assertArrayEquals(bytes.copyOfRange(offset, offset + page.size), page)
        }
        assertEquals(1, server.requestCount)
    }

    @Test
    fun inconsistentTruncatedMissingOrUnrangedResponsesFailInsteadOfServingWrongBytes() {
        val bad =
            listOf(
                MockResponse().setResponseCode(200).setBody("abc"),
                MockResponse().setResponseCode(206).setBody("abc"),
                partial("bytes 1-3/4", "abc"),
                partial("bytes 0-2/3", "ab"),
                partial("bytes 0-2/3", "abcd"),
                partial("bytes 0-5/3", "abcdef"),
                partial("bytes 0-2/3", "abc").setHeader("Content-Encoding", "gzip"),
                MockResponse().setResponseCode(500),
            )
        bad.forEach { response ->
            server.enqueue(response)
            assertThrows(IOException::class.java) { reader.size() }
        }
        server.enqueue(partial("bytes 0-2/3", "abc"))
        assertEquals(3L, reader.size())
        val result = ByteArray(3)
        assertEquals(3, reader.read(0L, 3, result))
        assertArrayEquals("abc".toByteArray(), result)
    }

    @Test
    fun aSeekCannotSilentlySpliceAnotherRepresentation() {
        server.enqueue(partial("bytes 0-3/4", "abcd").setHeader("ETag", "\"version-1\""))
        server.enqueue(partial("bytes 1-3/4", "XYZ").setHeader("ETag", "\"version-2\""))
        assertEquals(4L, reader.size())
        assertThrows(IOException::class.java) { reader.read(1L, 2, ByteArray(2)) }
        server.takeRequest(2, TimeUnit.SECONDS)
        assertEquals("\"version-1\"", server.takeRequest(2, TimeUnit.SECONDS)?.getHeader("If-Range"))
    }

    @Test
    fun redirectsDoNotMakeASecondRequest() {
        server.enqueue(MockResponse().setResponseCode(302).setHeader("Location", server.url("/must-not-read")))
        assertThrows(IOException::class.java) { reader.size() }
        assertEquals(1, server.requestCount)
        assertFalse(AppleWallpaperReader.client.followRedirects)
    }

    @Test
    fun closeCancelsAnActiveRequestAndNeverReopensIt() {
        server.enqueue(partial("bytes 0-2/3", "abc").setBodyDelay(2, TimeUnit.SECONDS))
        val worker = Executors.newSingleThreadExecutor()
        try {
            val future = worker.submit<Boolean> { runCatching { reader.read(0L, 3, ByteArray(3)) }.exceptionOrNull() is IOException }
            assertTrue(server.takeRequest(2, TimeUnit.SECONDS) != null)
            reader.close()
            assertTrue(future.get(3, TimeUnit.SECONDS))
            assertThrows(IOException::class.java) { reader.size() }
            assertEquals(1, server.requestCount)
        } finally {
            worker.shutdownNow()
        }
    }

    @Test
    fun cancellationDoesNotCloseTheBodyWhileAnotherThreadIsReadingIt() {
        val entered = CountDownLatch(1)
        val resume = CountDownLatch(1)
        val closes = AtomicInteger()
        val client =
            AppleWallpaperReader.client
                .newBuilder()
                .addInterceptor { chain ->
                    val response = chain.proceed(chain.request())
                    val body = response.body
                    val source =
                        object : ForwardingSource(body.source()) {
                            override fun read(
                                sink: Buffer,
                                byteCount: Long,
                            ): Long {
                                entered.countDown()
                                check(resume.await(5, TimeUnit.SECONDS))
                                return super.read(sink, byteCount)
                            }

                            override fun close() {
                                closes.incrementAndGet()
                                super.close()
                            }
                        }
                    response.newBuilder().body(source.buffer().asResponseBody(body.contentType(), body.contentLength())).build()
                }.build()
        reader = AppleWallpaperReader(server.url("/fixture.mov"), client)
        server.enqueue(partial("bytes 0-2/3", "abc"))
        val worker = Executors.newSingleThreadExecutor()
        try {
            val reading = worker.submit<Throwable?> { runCatching { reader.read(0, 3, ByteArray(3)) }.exceptionOrNull() }
            assertTrue(entered.await(5, TimeUnit.SECONDS))
            reader.close()
            reader.close()
            assertEquals(0, closes.get(), "The active read still owns the response body")
            resume.countDown()
            assertTrue(reading.get(5, TimeUnit.SECONDS) is IOException)
            assertEquals(1, closes.get())
            assertThrows(IOException::class.java) { reader.read(0, 1, ByteArray(1)) }
            assertEquals(1, server.requestCount)
        } finally {
            resume.countDown()
            worker.shutdownNow()
        }
    }

    private fun partial(
        range: String,
        bytes: String,
    ): MockResponse = MockResponse().setResponseCode(206).setHeader("Content-Range", range).setBody(bytes)

    private fun enqueue(
        start: Int,
        end: Int,
        file: ByteArray,
    ) {
        server.enqueue(
            MockResponse()
                .setResponseCode(206)
                .setHeader("Content-Range", "bytes $start-$end/${file.size}")
                .setBody(Buffer().write(file, start, end - start + 1)),
        )
    }
}
