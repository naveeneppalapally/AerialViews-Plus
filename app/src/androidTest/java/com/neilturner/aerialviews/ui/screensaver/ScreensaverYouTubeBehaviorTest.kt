package com.neilturner.aerialviews.ui.screensaver

import android.content.Context
import android.content.SharedPreferences
import android.os.SystemClock
import android.view.KeyEvent
import androidx.preference.PreferenceManager
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.providers.curated.CuratedDatabase
import com.neilturner.aerialviews.providers.curated.CuratedRepository
import com.neilturner.aerialviews.providers.curated.StreamingCatalogFixtures
import com.neilturner.aerialviews.providers.youtube.StreamExtractor
import com.neilturner.aerialviews.providers.youtube.YouTubeCacheDatabase
import com.neilturner.aerialviews.providers.youtube.YouTubePlaybackUrls
import com.neilturner.aerialviews.testing.YouTubeInstrumentationFixtures
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import timber.log.Timber
import java.io.BufferedInputStream
import java.io.File
import java.io.RandomAccessFile
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.roundToLong

@RunWith(AndroidJUnit4::class)
class ScreensaverYouTubeBehaviorTest {
    private lateinit var context: Context
    private lateinit var prefs: SharedPreferences
    private lateinit var database: YouTubeCacheDatabase
    private var localServer: LocalRangeMediaServer? = null

    @Before
    fun setUp() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        context = instrumentation.targetContext
        prefs = PreferenceManager.getDefaultSharedPreferences(context)
        database = YouTubeCacheDatabase.getInstance(context)

        CuratedRepository.resetTestState()
        StreamingCatalogFixtures.remove(context)
        runBlocking { CuratedDatabase.get(context).clearAllTables() }
        YouTubeInstrumentationFixtures.resetAppState(context, database, prefs)

        val fixtureFile = File(context.cacheDir, "screensaver-smoke-fixture.mp4")
        instrumentation.context.assets.open("curation-boundary-fixture.mp4").use { input ->
            fixtureFile.outputStream().use { output -> input.copyTo(output) }
        }
        val server = LocalRangeMediaServer(fixtureFile).also { it.start() }
        localServer = server

        YouTubeInstrumentationFixtures.configureYouTubeOnlyPlayback(
            context = context,
            prefs = prefs,
            quality = "1080p",
        )
        YouTubeVideoPrefs.approvedOnly = true
        YouTubeVideoPrefs.playbackLengthMode = "segment"
        YouTubeVideoPrefs.playbackMaxMinutes = 8

        val rows =
            (1..24).map { index ->
                val padded = index.toString().padStart(4, '0')
                StreamingCatalogFixtures.row(
                    videoId = "smoketv$padded",
                    start = 0L,
                    end = 180_000L,
                    theme = "NATURE",
                )
            }
        StreamingCatalogFixtures.install(context, rows, reviewed = true)
        CuratedRepository.testStreamExtractorOverride =
            object : StreamExtractor {
                override suspend fun extractPlaybackStreams(
                    videoPageUrl: String,
                    preferredQuality: String,
                    preferVideoOnly: Boolean,
                    allowAdaptiveManifests: Boolean,
                    preferAdaptiveManifests: Boolean,
                    preferManifests: Boolean,
                ): YouTubePlaybackUrls {
                    val videoId = videoPageUrl.substringAfter("v=").ifBlank { "smoketv0001" }
                    return YouTubePlaybackUrls(
                        videoUrl = "http://127.0.0.1:${server.port}/fixture.mp4?vid=$videoId",
                    )
                }
            }
    }

    @After
    fun tearDown() {
        CuratedRepository.resetTestState()
        StreamingCatalogFixtures.remove(context)
        runBlocking { CuratedDatabase.get(context).clearAllTables() }
        YouTubeInstrumentationFixtures.resetAppState(context, database, prefs)
        localServer?.stop()
        localServer = null
    }

    @Test
    fun dpadRightAdvancesToDifferentYouTubeVideoWithinReasonableTime() {
        ActivityScenario.launch(TestActivity::class.java).use { scenario ->
            val initialSnapshot =
                waitForSnapshot(
                    scenario = scenario,
                    timeoutMs = 30_000L,
                ) { snapshot ->
                    snapshot.canSkip && snapshot.videoId.isNotBlank()
                }

            val latenciesMs = mutableListOf<Long>()
            val transitions = mutableListOf<String>()
            var previousVideoId = initialSnapshot.videoId

            repeat(10) {
                val startedAt = SystemClock.elapsedRealtime()
                dispatchNextKey(scenario)
                val nextSnapshot =
                    waitForSnapshot(
                        scenario = scenario,
                        timeoutMs = 10_000L,
                    ) { snapshot ->
                        snapshot.canSkip && snapshot.videoId.isNotBlank() && snapshot.videoId != previousVideoId
                    }

                latenciesMs += SystemClock.elapsedRealtime() - startedAt
                transitions += "$previousVideoId -> ${nextSnapshot.videoId}"
                previousVideoId = nextSnapshot.videoId
            }

            val sortedLatencies = latenciesMs.sorted()
            val medianLatencyMs =
                if (sortedLatencies.isEmpty()) {
                    0L
                } else {
                    val middle = sortedLatencies.size / 2
                    if (sortedLatencies.size % 2 == 0) {
                        ((sortedLatencies[middle - 1] + sortedLatencies[middle]) / 2.0).roundToLong()
                    } else {
                        sortedLatencies[middle]
                    }
                }
            val maxLatencyMs = latenciesMs.maxOrNull() ?: 0L

            Timber.i(
                "Screensaver next-button timings ms=%s median=%s max=%s transitions=%s",
                latenciesMs,
                medianLatencyMs,
                maxLatencyMs,
                transitions,
            )

            assertTrue("Expected all skip transitions to stay under 8000ms, got $latenciesMs", maxLatencyMs < 8_000L)
            assertTrue("Expected median skip latency under 4000ms, got $medianLatencyMs ms", medianLatencyMs < 4_000L)
        }
    }

    private fun dispatchNextKey(scenario: ActivityScenario<TestActivity>) {
        scenario.onActivity { activity ->
            activity.dispatchKeyEvent(KeyEvent(KeyEvent.ACTION_DOWN, KeyEvent.KEYCODE_DPAD_RIGHT))
            activity.dispatchKeyEvent(KeyEvent(KeyEvent.ACTION_UP, KeyEvent.KEYCODE_DPAD_RIGHT))
        }
    }

    private fun waitForSnapshot(
        scenario: ActivityScenario<TestActivity>,
        timeoutMs: Long,
        predicate: (ControllerSnapshot) -> Boolean,
    ): ControllerSnapshot {
        val deadline = SystemClock.elapsedRealtime() + timeoutMs
        var lastSnapshot = ControllerSnapshot()
        while (SystemClock.elapsedRealtime() < deadline) {
            lastSnapshot = currentSnapshot(scenario)
            if (predicate(lastSnapshot)) {
                return lastSnapshot
            }
            SystemClock.sleep(100L)
        }
        throw AssertionError("Timed out waiting for screensaver snapshot. Last snapshot=$lastSnapshot")
    }

    private fun currentSnapshot(scenario: ActivityScenario<TestActivity>): ControllerSnapshot {
        var snapshot = ControllerSnapshot()
        scenario.onActivity { activity ->
            val controller = runCatching { getFieldValue<Any?>(activity, "screenController") }.getOrNull()
            if (controller == null) {
                snapshot = ControllerSnapshot()
                return@onActivity
            }

            val canSkip = runCatching { getFieldValue<Boolean>(controller, "canSkip") }.getOrDefault(false)
            val currentMedia = runCatching { getFieldValue<Any?>(controller, "currentMedia") }.getOrNull()
            val currentUri =
                currentMedia
                    ?.let { media ->
                        runCatching {
                            media.javaClass
                                .getMethod("getUri")
                                .invoke(media)
                                ?.toString()
                                .orEmpty()
                        }.getOrDefault("")
                    }.orEmpty()
            val videoId =
                currentMedia
                    ?.let { media ->
                        runCatching {
                            val metadata = media.javaClass.getMethod("getMetadata").invoke(media)
                            val exif = metadata?.javaClass?.getMethod("getExif")?.invoke(metadata)
                            exif
                                ?.javaClass
                                ?.getMethod("getDescription")
                                ?.invoke(exif)
                                ?.toString()
                                .orEmpty()
                        }.getOrDefault("")
                    }.orEmpty()
            snapshot = ControllerSnapshot(canSkip = canSkip, videoId = videoId, uri = currentUri)
        }
        return snapshot
    }

    @Suppress("UNCHECKED_CAST")
    private fun <T> getFieldValue(
        instance: Any,
        fieldName: String,
    ): T {
        var currentClass: Class<*>? = instance.javaClass
        while (currentClass != null) {
            val field = runCatching { currentClass.getDeclaredField(fieldName) }.getOrNull()
            if (field != null) {
                field.isAccessible = true
                return field.get(instance) as T
            }
            currentClass = currentClass.superclass
        }
        error("Unable to find field $fieldName on ${instance.javaClass.name}")
    }

    private data class ControllerSnapshot(
        val canSkip: Boolean = false,
        val videoId: String = "",
        val uri: String = "",
    )

    private class LocalRangeMediaServer(
        private val file: File,
    ) {
        private val running = AtomicBoolean(false)
        private val executor = Executors.newCachedThreadPool()
        private var serverSocket: ServerSocket? = null
        var port: Int = 0
            private set

        fun start() {
            val socket = ServerSocket(0, 16, InetAddress.getByName("127.0.0.1"))
            serverSocket = socket
            port = socket.localPort
            running.set(true)
            executor.execute {
                while (running.get()) {
                    val client = runCatching { socket.accept() }.getOrNull() ?: break
                    executor.execute { handleClient(client) }
                }
            }
        }

        fun stop() {
            running.set(false)
            runCatching { serverSocket?.close() }
            executor.shutdownNow()
        }

        private fun handleClient(client: Socket) {
            client.use { socket ->
                val input = BufferedInputStream(socket.getInputStream())
                val requestLine = readLine(input) ?: return
                val parts = requestLine.split(' ')
                if (parts.size < 2) return
                val method = parts[0].uppercase()
                var rangeHeader: String? = null
                while (true) {
                    val line = readLine(input) ?: break
                    if (line.isEmpty()) break
                    if (line.startsWith("Range:", ignoreCase = true)) {
                        rangeHeader = line.substringAfter(':').trim()
                    }
                }
                val fileLength = file.length()
                var start = 0L
                var end = fileLength - 1
                var partial = false
                if (rangeHeader != null && rangeHeader.startsWith("bytes=")) {
                    val spec = rangeHeader.removePrefix("bytes=").substringBefore(',').trim()
                    val startStr = spec.substringBefore('-', "")
                    val endStr = spec.substringAfter('-', "")
                    if (startStr.isNotEmpty()) {
                        start = startStr.toLongOrNull()?.coerceIn(0L, fileLength - 1) ?: 0L
                        end = endStr.toLongOrNull()?.coerceIn(start, fileLength - 1) ?: (fileLength - 1)
                        partial = true
                    }
                }
                val contentLength = (end - start + 1).coerceAtLeast(0L)
                val status = if (partial) "206 Partial Content" else "200 OK"
                val headers =
                    buildString {
                        append("HTTP/1.1 $status\r\n")
                        append("Content-Type: video/mp4\r\n")
                        append("Accept-Ranges: bytes\r\n")
                        append("Content-Length: $contentLength\r\n")
                        if (partial) {
                            append("Content-Range: bytes $start-$end/$fileLength\r\n")
                        }
                        append("Connection: close\r\n\r\n")
                    }
                val out = socket.getOutputStream()
                out.write(headers.toByteArray(Charsets.US_ASCII))
                if (method != "HEAD" && contentLength > 0L) {
                    RandomAccessFile(file, "r").use { raf ->
                        raf.seek(start)
                        val buf = ByteArray(16 * 1024)
                        var remaining = contentLength
                        while (remaining > 0L) {
                            val toRead = minOf(buf.size.toLong(), remaining).toInt()
                            val n = raf.read(buf, 0, toRead)
                            if (n <= 0) break
                            out.write(buf, 0, n)
                            remaining -= n
                        }
                    }
                }
                out.flush()
            }
        }

        private fun readLine(input: BufferedInputStream): String? {
            val bytes = ArrayList<Byte>(64)
            while (true) {
                val b = input.read()
                if (b == -1) {
                    return if (bytes.isEmpty()) null else bytes.toByteArray().toString(Charsets.UTF_8)
                }
                if (b == '\n'.code) {
                    val len = if (bytes.isNotEmpty() && bytes.last() == '\r'.code.toByte()) bytes.size - 1 else bytes.size
                    return bytes.take(len).toByteArray().toString(Charsets.UTF_8)
                }
                bytes.add(b.toByte())
            }
        }
    }
}
