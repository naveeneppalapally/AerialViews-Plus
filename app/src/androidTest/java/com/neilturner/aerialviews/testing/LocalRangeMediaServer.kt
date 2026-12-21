package com.neilturner.aerialviews.testing

import android.content.Context
import java.io.BufferedInputStream
import java.io.File
import java.io.RandomAccessFile
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.util.Collections
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger

/**
 * Reusable in-process HTTP/1.1 Range server for deterministic androidTest media playback
 * and network fault simulation without contacting external servers.
 */
class LocalRangeMediaServer {
    sealed interface RouteBehavior {
        data class ServeFile(
            val file: File,
            val contentType: String = contentTypeFor(file.name),
            val initialDelayMs: Long = 0L,
            val perChunkDelayMs: Long = 0L,
            val chunkBytes: Int = 16 * 1024,
        ) : RouteBehavior

        data class HttpError(
            val code: Int,
            val reason: String,
            val headers: Map<String, String> = emptyMap(),
            val body: String = "",
        ) : RouteBehavior

        data class TruncatedFile(
            val file: File,
            val maxBytes: Long,
            val contentType: String = contentTypeFor(file.name),
            val delayBeforeCloseMs: Long = 0L,
        ) : RouteBehavior

        data class CorruptPayload(
            val bytes: ByteArray = "NOT_A_VALID_MP4_STREAM".toByteArray(),
            val contentType: String = "video/mp4",
        ) : RouteBehavior

        data class FailRangeSeek(
            val file: File,
            val seekErrorCode: Int = 500,
            val contentType: String = contentTypeFor(file.name),
            val initialChunkDelayMs: Long = 150L,
        ) : RouteBehavior

        // Resolve each request against the live fixture clock, independent of polls or retries.
        data class LivePlaylist(
            val current: () -> ServeFile?,
        ) : RouteBehavior

        data class Sequence(
            val steps: List<RouteBehavior>,
            val fallback: RouteBehavior = steps.last(),
        ) : RouteBehavior
    }

    data class RecordedRequest(
        val method: String,
        val path: String,
        val query: String,
        val rangeHeader: String?,
        val timestampMs: Long,
    )

    private val running = AtomicBoolean(false)
    private val executor = Executors.newCachedThreadPool()
    private var serverSocket: ServerSocket? = null
    private val routes = ConcurrentHashMap<String, RouteBehavior>()
    private val sequenceCounters = ConcurrentHashMap<String, AtomicInteger>()
    private val requests = Collections.synchronizedList(mutableListOf<RecordedRequest>())

    var defaultBehavior: RouteBehavior? = null
    var port: Int = 0
        private set

    fun start(): LocalRangeMediaServer {
        check(!running.get()) { "LocalRangeMediaServer already started" }
        val socket = ServerSocket(0, 32, InetAddress.getByName("127.0.0.1"))
        serverSocket = socket
        port = socket.localPort
        running.set(true)
        executor.execute {
            while (running.get()) {
                val client = runCatching { socket.accept() }.getOrNull() ?: break
                executor.execute { handleClient(client) }
            }
        }
        return this
    }

    fun stop() {
        running.set(false)
        runCatching { serverSocket?.close() }
        executor.shutdownNow()
    }

    fun urlFor(path: String): String {
        val normalized = if (path.startsWith("/")) path else "/$path"
        return "http://127.0.0.1:$port$normalized"
    }

    fun registerFile(
        path: String,
        file: File,
        contentType: String = contentTypeFor(file.name),
        initialDelayMs: Long = 0L,
        perChunkDelayMs: Long = 0L,
    ) {
        registerBehavior(
            path,
            RouteBehavior.ServeFile(
                file = file,
                contentType = contentType,
                initialDelayMs = initialDelayMs,
                perChunkDelayMs = perChunkDelayMs,
            ),
        )
    }

    fun registerBehavior(
        path: String,
        behavior: RouteBehavior,
    ) {
        val normalized = normalizePath(path)
        routes[normalized] = behavior
        sequenceCounters[normalized] = AtomicInteger(0)
    }

    fun clearRoutes() {
        routes.clear()
        sequenceCounters.clear()
    }

    fun clearRequests() {
        synchronized(requests) {
            requests.clear()
        }
    }

    fun recordedRequests(): List<RecordedRequest> = synchronized(requests) { requests.toList() }

    private fun handleClient(client: Socket) {
        runCatching {
            client.use { socket ->
                val input = BufferedInputStream(socket.getInputStream())
                val requestLine = readLine(input) ?: return
                val parts = requestLine.split(' ')
                if (parts.size < 2) return
                val method = parts[0].uppercase()
                val rawTarget = parts[1]
                val path = normalizePath(rawTarget.substringBefore('?'))
                val query = rawTarget.substringAfter('?', "")
                var rangeHeader: String? = null
                while (true) {
                    val line = readLine(input) ?: break
                    if (line.isEmpty()) break
                    if (line.startsWith("Range:", ignoreCase = true)) {
                        rangeHeader = line.substringAfter(':').trim()
                    }
                }
                requests.add(
                    RecordedRequest(
                        method = method,
                        path = path,
                        query = query,
                        rangeHeader = rangeHeader,
                        timestampMs = System.currentTimeMillis(),
                    ),
                )

                val behavior = resolveBehavior(rawTarget, path)
                if (behavior == null) {
                    writeHttpError(socket, method, 404, "Not Found", emptyMap(), "Missing route: $path")
                    return
                }
                dispatchBehavior(socket, method, rangeHeader, behavior)
            }
        }
    }

    private fun resolveBehavior(
        rawTarget: String,
        path: String,
    ): RouteBehavior? {
        val exact = routes[normalizePath(rawTarget)] ?: routes[path] ?: defaultBehavior ?: return null
        if (exact !is RouteBehavior.Sequence) {
            return exact
        }
        val counterKey = if (routes.containsKey(normalizePath(rawTarget))) normalizePath(rawTarget) else path
        val index = sequenceCounters.getOrPut(counterKey) { AtomicInteger(0) }.getAndIncrement()
        return exact.steps.getOrElse(index) { exact.fallback }
    }

    private fun dispatchBehavior(
        socket: Socket,
        method: String,
        rangeHeader: String?,
        behavior: RouteBehavior,
    ) {
        when (behavior) {
            is RouteBehavior.ServeFile -> {
                if (behavior.initialDelayMs > 0L) {
                    Thread.sleep(behavior.initialDelayMs)
                }
                serveFile(
                    socket = socket,
                    method = method,
                    rangeHeader = rangeHeader,
                    file = behavior.file,
                    contentType = behavior.contentType,
                    maxBytes = Long.MAX_VALUE,
                    perChunkDelayMs = behavior.perChunkDelayMs,
                    chunkBytes = behavior.chunkBytes,
                )
            }

            is RouteBehavior.HttpError -> {
                writeHttpError(
                    socket = socket,
                    method = method,
                    code = behavior.code,
                    reason = behavior.reason,
                    headers = behavior.headers,
                    body = behavior.body,
                )
            }

            is RouteBehavior.TruncatedFile -> {
                serveFile(
                    socket = socket,
                    method = method,
                    rangeHeader = rangeHeader,
                    file = behavior.file,
                    contentType = behavior.contentType,
                    maxBytes = behavior.maxBytes,
                    perChunkDelayMs = 0L,
                )
                if (behavior.delayBeforeCloseMs > 0L) {
                    Thread.sleep(behavior.delayBeforeCloseMs)
                }
            }

            is RouteBehavior.CorruptPayload -> {
                val out = socket.getOutputStream()
                val headers =
                    buildString {
                        append("HTTP/1.1 200 OK\r\n")
                        append("Content-Type: ${behavior.contentType}\r\n")
                        append("Accept-Ranges: bytes\r\n")
                        append("Content-Length: ${behavior.bytes.size}\r\n")
                        append("Connection: close\r\n\r\n")
                    }
                out.write(headers.toByteArray(Charsets.US_ASCII))
                if (method != "HEAD") {
                    out.write(behavior.bytes)
                }
                out.flush()
            }

            is RouteBehavior.FailRangeSeek -> {
                val requestedRangeStart =
                    rangeHeader
                        ?.takeIf { it.startsWith("bytes=") }
                        ?.removePrefix("bytes=")
                        ?.substringBefore('-')
                        ?.trim()
                        ?.toLongOrNull()
                        ?: 0L
                if (requestedRangeStart > 0L) {
                    writeHttpError(
                        socket = socket,
                        method = method,
                        code = behavior.seekErrorCode,
                        reason = "Simulated Range Seek Failure",
                        headers = emptyMap(),
                        body = "",
                    )
                } else {
                    serveFile(
                        socket = socket,
                        method = method,
                        rangeHeader = rangeHeader,
                        file = behavior.file,
                        contentType = behavior.contentType,
                        maxBytes = 49_152L,
                        perChunkDelayMs = behavior.initialChunkDelayMs,
                    )
                }
            }

            is RouteBehavior.LivePlaylist -> {
                val playlist = behavior.current()
                if (playlist == null) {
                    writeHttpError(socket, method, 410, "Fixture expired", emptyMap(), "")
                } else {
                    dispatchBehavior(socket, method, rangeHeader, playlist)
                }
            }

            is RouteBehavior.Sequence -> {
                dispatchBehavior(socket, method, rangeHeader, behavior.fallback)
            }
        }
    }

    private fun writeHttpError(
        socket: Socket,
        method: String,
        code: Int,
        reason: String,
        headers: Map<String, String>,
        body: String,
    ) {
        val bodyBytes = body.toByteArray(Charsets.UTF_8)
        val headerText =
            buildString {
                append("HTTP/1.1 $code $reason\r\n")
                append("Content-Type: text/plain; charset=utf-8\r\n")
                append("Content-Length: ${bodyBytes.size}\r\n")
                headers.forEach { (k, v) -> append("$k: $v\r\n") }
                append("Connection: close\r\n\r\n")
            }
        val out = socket.getOutputStream()
        out.write(headerText.toByteArray(Charsets.US_ASCII))
        if (method != "HEAD" && bodyBytes.isNotEmpty()) {
            out.write(bodyBytes)
        }
        out.flush()
    }

    private fun serveFile(
        socket: Socket,
        method: String,
        rangeHeader: String?,
        file: File,
        contentType: String,
        maxBytes: Long,
        perChunkDelayMs: Long,
        chunkBytes: Int = 16 * 1024,
    ) {
        require(chunkBytes in 1..(16 * 1024))
        val fileLength = file.length()
        if (fileLength <= 0L) {
            writeHttpError(socket, method, 404, "Not Found", emptyMap(), "")
            return
        }
        var start = 0L
        var end = fileLength - 1
        var partial = false
        if (rangeHeader != null && rangeHeader.startsWith("bytes=")) {
            val spec = rangeHeader.removePrefix("bytes=").substringBefore(',').trim()
            val startStr = spec.substringBefore('-', "")
            val endStr = spec.substringAfter('-', "")
            if (startStr.isEmpty() && endStr.isNotEmpty()) {
                val suffix = endStr.toLongOrNull() ?: 0L
                start = (fileLength - suffix).coerceAtLeast(0L)
                end = fileLength - 1
                partial = true
            } else if (startStr.isNotEmpty()) {
                val parsedStart = startStr.toLongOrNull() ?: 0L
                if (parsedStart >= fileLength) {
                    writeHttpError(
                        socket = socket,
                        method = method,
                        code = 416,
                        reason = "Range Not Satisfiable",
                        headers = mapOf("Content-Range" to "bytes */$fileLength"),
                        body = "",
                    )
                    return
                }
                start = parsedStart.coerceAtLeast(0L)
                end = endStr.toLongOrNull()?.coerceIn(start, fileLength - 1) ?: (fileLength - 1)
                partial = true
            }
        }
        val contentLength = (end - start + 1).coerceAtLeast(0L)
        val status = if (partial) "206 Partial Content" else "200 OK"
        val headers =
            buildString {
                append("HTTP/1.1 $status\r\n")
                append("Content-Type: $contentType\r\n")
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
                val buf = ByteArray(chunkBytes)
                var remaining = minOf(contentLength, maxBytes)
                while (remaining > 0L) {
                    val toRead = minOf(buf.size.toLong(), remaining).toInt()
                    val n = raf.read(buf, 0, toRead)
                    if (n <= 0) break
                    out.write(buf, 0, n)
                    out.flush()
                    remaining -= n
                    if (perChunkDelayMs > 0L && remaining > 0L) {
                        Thread.sleep(perChunkDelayMs)
                    }
                }
            }
        }
        out.flush()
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

    private fun normalizePath(path: String): String = if (path.startsWith("/")) path else "/$path"

    companion object {
        fun copyTestAsset(
            testContext: Context,
            targetDir: File,
            assetName: String,
            targetName: String = assetName,
        ): File {
            targetDir.mkdirs()
            val outFile = File(targetDir, targetName)
            testContext.assets.open(assetName).use { input ->
                outFile.outputStream().use { output -> input.copyTo(output) }
            }
            return outFile
        }

        private fun contentTypeFor(name: String): String =
            when (name.substringAfterLast('.', "").lowercase()) {
                "webm" -> "video/webm"
                "m4a", "aac" -> "audio/mp4"
                "mpd" -> "application/dash+xml"
                else -> "video/mp4"
            }
    }
}
