package com.neilturner.aerialviews.services.projectivy

import okhttp3.Call
import okhttp3.HttpUrl
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import java.io.Closeable
import java.io.EOFException
import java.io.IOException
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference

/** A descriptor has one streaming range response, reused for sequential player reads. Cancellation can race a read. */
internal class AppleWallpaperReader(
    private val url: HttpUrl,
    private val calls: Call.Factory,
) : Closeable {
    private enum class State { IDLE, IN_USE, CLOSED }

    private var total = -1L
    private var next = -1L
    private var endExclusive = -1L
    private var strongTag: String? = null

    private val state = AtomicReference(State.IDLE)
    private val current = AtomicReference<Call?>()
    private val response = AtomicReference<Response?>()

    fun size(): Long = withBody { contentSize() }

    private fun contentSize(): Long {
        if (total < 0L) openAt(0L)
        return total
    }

    fun read(
        offset: Long,
        size: Int,
        data: ByteArray,
    ): Int = withBody { readBytes(offset, size, data) }

    private fun readBytes(
        offset: Long,
        size: Int,
        data: ByteArray,
    ): Int {
        if (offset < 0 || size !in 0..data.size) throw IOException("Invalid read range")
        if (size == 0) return 0
        val wanted = minOf(size.toLong(), (contentSize() - offset).coerceAtLeast(0L)).toInt()
        var copied = 0
        try {
            while (copied < wanted) {
                val position = offset + copied
                if (response.get() == null || position != next) openAt(position)
                val body = response.get()?.body?.source() ?: throw IOException("Apple media read cancelled")
                val n = body.read(data, copied, minOf((wanted - copied).toLong(), endExclusive - next).toInt())
                if (n <= 0) throw EOFException("Truncated Apple media range")
                copied += n
                next += n
                if (next == endExclusive) {
                    if (!body.exhausted()) throw IOException("Excess bytes in range")
                    response.getAndSet(null)?.close()
                    current.set(null)
                }
            }
            ensureOpen()
            return copied
        } catch (failure: IOException) {
            discard()
            throw failure
        } catch (failure: IllegalStateException) {
            // Okio may report an already-closed source if Android cancelled during a read.
            ensureOpen()
            throw failure
        }
    }

    private fun openAt(start: Long) {
        discard()
        val request =
            Request
                .Builder()
                .url(url)
                .header("Range", "bytes=$start-")
                .header("Accept-Encoding", "identity")
                .apply { strongTag?.let { header("If-Range", it) } }
                .build()
        val call = calls.newCall(request)
        current.set(call)
        var bound = false
        try {
            ensureOpen()
            val opened = call.execute()
            response.set(opened)
            ensureOpen()
            if (opened.code != 206 || !opened.header("Content-Encoding", "identity").equals("identity", true)) {
                throw IOException("Apple media did not provide an identity-encoded partial response")
            }
            val match = range.matchEntire(opened.header("Content-Range").orEmpty()) ?: throw IOException("Missing byte range")
            val (first, last, length) = match.groupValues.drop(1).map { it.toLongOrNull() ?: throw IOException("Invalid byte range") }
            val contentLength = opened.header("Content-Length")
            if (first != start || last < first || length <= last || (total >= 0 && total != length) ||
                (contentLength != null && contentLength.toLongOrNull() != last - first + 1)
            ) {
                throw IOException("Inconsistent Apple media range")
            }
            val tag = opened.header("ETag")?.takeIf { it.length >= 2 && it.startsWith('"') && it.endsWith('"') }
            if (strongTag != null && strongTag != tag) throw IOException("Apple media changed")
            strongTag = tag
            next = first
            endExclusive = last + 1
            total = length
            bound = true
        } finally {
            if (!bound) discard()
        }
    }

    // Only the operation that owns the response may read or close its Okio source.
    private inline fun <T> withBody(operation: () -> T): T =
        synchronized(this) {
            if (!state.compareAndSet(State.IDLE, State.IN_USE)) throw IOException("Apple wallpaper descriptor closed")
            try {
                operation()
            } finally {
                if (!state.compareAndSet(State.IN_USE, State.IDLE)) discard()
            }
        }

    private fun ensureOpen() {
        if (state.get() == State.CLOSED) throw IOException("Apple wallpaper descriptor closed")
    }

    private fun discard() {
        current.getAndSet(null)?.cancel()
        response.getAndSet(null)?.close()
    }

    override fun close() {
        // Interrupt the socket immediately, but let an active operation close its own body.
        when (state.getAndSet(State.CLOSED)) {
            State.IN_USE -> current.get()?.cancel()
            State.IDLE -> discard()
            else -> Unit
        }
    }

    companion object {
        val client: OkHttpClient by lazy {
            OkHttpClient
                .Builder()
                .followRedirects(false)
                .followSslRedirects(false)
                .retryOnConnectionFailure(false)
                .connectTimeout(10, TimeUnit.SECONDS)
                .readTimeout(20, TimeUnit.SECONDS)
                .build()
        }

        private val range = Regex("""bytes (\d+)-(\d+)/(\d+)""", RegexOption.IGNORE_CASE)
    }
}
