package com.neilturner.aerialviews.providers.webdav

import android.annotation.SuppressLint
import android.net.Uri
import androidx.media3.common.C
import androidx.media3.datasource.BaseDataSource
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSpec
import com.neilturner.aerialviews.data.network.SambaHelper
import okhttp3.Credentials
import okhttp3.Request
import okhttp3.Response
import timber.log.Timber
import java.io.EOFException
import java.io.IOException
import java.io.InputStream
import java.util.concurrent.TimeUnit
import kotlin.math.min

@SuppressLint("UnsafeOptInUsageError")
class WebDavDataSource(
    private val validateSsl: Boolean = true,
) : BaseDataSource(true) {
    private lateinit var dataSpec: DataSpec

    private var response: Response? = null
    private var inputStream: InputStream? = null
    private var opened = false

    private var bytesRemaining: Long = C.LENGTH_UNSET.toLong()

    @SuppressLint("UnsafeOptInUsageError")
    override fun open(dataSpec: DataSpec): Long {
        transferInitializing(dataSpec)
        this.dataSpec = dataSpec

        val startTime = System.currentTimeMillis()
        openWebDavFile(dataSpec.position, dataSpec.length)
        val connectionTime = System.currentTimeMillis() - startTime
        Timber.i("WebDAV connection established in ${connectionTime}ms (Size: $bytesRemaining bytes)")

        opened = true
        transferStarted(dataSpec)
        return bytesRemaining
    }

    @SuppressLint("UnsafeOptInUsageError")
    override fun read(
        buffer: ByteArray,
        offset: Int,
        readLength: Int,
    ): Int = readInternal(buffer, offset, readLength)

    override fun getUri(): Uri = dataSpec.uri

    @SuppressLint("UnsafeOptInUsageError")
    override fun close() {
        var streamError: IOException? = null
        try {
            inputStream?.close()
        } catch (e: IOException) {
            streamError = e
        } finally {
            inputStream = null
            runCatching { response?.close() }
            response = null
            if (opened) {
                opened = false
                transferEnded()
            }
        }
        if (streamError != null) {
            throw streamError
        }
    }

    private fun openWebDavFile(
        offset: Long,
        requestedLength: Long,
    ) {
        val urlWithUserInfo = dataSpec.uri.toString()

        val (userName, password) = SambaHelper.parseUserInfo(dataSpec.uri)
        val url = stripUserInfo(urlWithUserInfo)
        val okHttpClient = sharedClient(validateSsl, userName, password)

        val rangeHeader =
            if (requestedLength != C.LENGTH_UNSET.toLong()) {
                "bytes=$offset-${offset + requestedLength - 1}"
            } else {
                "bytes=$offset-"
            }

        val request =
            Request
                .Builder()
                .url(url)
                .header("Range", rangeHeader)
                .apply {
                    if (userName.isNotEmpty()) {
                        header("Authorization", Credentials.basic(userName, password))
                    }
                }.build()

        val openedResponse = okHttpClient.newCall(request).execute()
        if (!openedResponse.isSuccessful) {
            openedResponse.close()
            throw IOException("Could not open $url: ${openedResponse.code} ${openedResponse.message}")
        }

        val stream = openedResponse.body.byteStream()
        if (openedResponse.code == 200 && offset > 0L) {
            try {
                skipFully(stream, offset)
            } catch (e: IOException) {
                runCatching { stream.close() }
                runCatching { openedResponse.close() }
                throw e
            }
        }

        response = openedResponse
        inputStream = stream
        bytesRemaining = resolveBytesRemaining(openedResponse, offset, requestedLength)
    }

    private fun resolveBytesRemaining(
        openedResponse: Response,
        offset: Long,
        requestedLength: Long,
    ): Long {
        if (openedResponse.code == 206) {
            val contentRange = openedResponse.header("Content-Range")
            if (contentRange != null) {
                val rangePart = contentRange.substringAfter("bytes ", "").substringBefore('/').trim()
                val totalPart = contentRange.substringAfterLast('/').trim().toLongOrNull()
                if (totalPart != null) {
                    val availableFromOffset = (totalPart - offset).coerceAtLeast(0L)
                    return if (requestedLength != C.LENGTH_UNSET.toLong()) {
                        min(availableFromOffset, requestedLength)
                    } else {
                        availableFromOffset
                    }
                }
                if (rangePart.contains('-')) {
                    val start = rangePart.substringBefore('-').trim().toLongOrNull()
                    val end = rangePart.substringAfter('-').trim().toLongOrNull()
                    if (start != null && end != null && end >= start) {
                        val span = end - start + 1L
                        return if (requestedLength != C.LENGTH_UNSET.toLong()) min(span, requestedLength) else span
                    }
                }
            }
            val bodyLen = openedResponse.body.contentLength()
            return if (bodyLen >= 0L) bodyLen else C.LENGTH_UNSET.toLong()
        }

        val contentLength = openedResponse.body.contentLength()
        if (contentLength < 0L) {
            return if (requestedLength != C.LENGTH_UNSET.toLong()) requestedLength else C.LENGTH_UNSET.toLong()
        }
        val availableFromOffset = (contentLength - offset).coerceAtLeast(0L)
        return if (requestedLength != C.LENGTH_UNSET.toLong()) {
            min(availableFromOffset, requestedLength)
        } else {
            availableFromOffset
        }
    }

    private fun skipFully(
        stream: InputStream,
        bytesToSkip: Long,
    ) {
        var remaining = bytesToSkip
        val scratch = ByteArray(8192)
        while (remaining > 0L) {
            val read = stream.read(scratch, 0, min(remaining, scratch.size.toLong()).toInt())
            if (read == -1) {
                throw EOFException("Stream ended while skipping to offset $bytesToSkip")
            }
            remaining -= read
        }
    }

    private fun stripUserInfo(url: String): String {
        val schemeSep = url.indexOf("://")
        if (schemeSep == -1) return url
        val afterScheme = url.substring(schemeSep + 3)
        val authority = afterScheme.substringBefore('/')
        if ('@' !in authority) return url
        val hostPart = authority.substringAfterLast('@')
        val pathPart = afterScheme.substring(authority.length)
        return "${url.substring(0, schemeSep)}://$hostPart$pathPart"
    }

    @SuppressLint("UnsafeOptInUsageError")
    @Throws(IOException::class)
    private fun readInternal(
        buffer: ByteArray,
        offset: Int,
        readLength: Int,
    ): Int {
        if (readLength == 0) {
            return 0
        }

        if (bytesRemaining == 0L) {
            return C.RESULT_END_OF_INPUT
        }

        val toRead =
            if (bytesRemaining != C.LENGTH_UNSET.toLong()) {
                min(readLength.toLong(), bytesRemaining).toInt()
            } else {
                readLength
            }

        val read = inputStream!!.read(buffer, offset, toRead)
        if (read == -1) {
            if (bytesRemaining != C.LENGTH_UNSET.toLong()) {
                throw EOFException()
            }
            return C.RESULT_END_OF_INPUT
        }

        if (bytesRemaining != C.LENGTH_UNSET.toLong()) {
            bytesRemaining -= read.toLong()
        }
        bytesTransferred(read)
        return read
    }

    private companion object {
        private val baseClients = java.util.concurrent.ConcurrentHashMap<Boolean, okhttp3.OkHttpClient>()

        private fun sharedClient(
            validateSsl: Boolean,
            userName: String,
            password: String,
        ): okhttp3.OkHttpClient {
            val base =
                baseClients.getOrPut(validateSsl) {
                    WebDavSslHelper
                        .createOkHttpClient(validateSsl)
                        .newBuilder()
                        .readTimeout(30, TimeUnit.SECONDS)
                        .build()
                }
            if (userName.isEmpty()) return base
            return base
                .newBuilder()
                .authenticator { _, response ->
                    if (response.request.header("Authorization") != null) return@authenticator null
                    response.request
                        .newBuilder()
                        .header("Authorization", Credentials.basic(userName, password))
                        .build()
                }.build()
        }
    }
}

class WebDavDataSourceFactory(
    private val validateSsl: Boolean = true,
) : DataSource.Factory {
    @SuppressLint("UnsafeOptInUsageError")
    override fun createDataSource(): DataSource = WebDavDataSource(validateSsl)
}
