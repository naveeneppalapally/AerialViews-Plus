package com.neilturner.aerialviews.providers.immich

import android.annotation.SuppressLint
import android.net.Uri
import androidx.media3.common.C
import androidx.media3.datasource.BaseDataSource
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSpec
import com.neilturner.aerialviews.data.network.ServerConfig
import com.neilturner.aerialviews.data.network.SslHelper
import com.neilturner.aerialviews.models.enums.ImmichAuthType
import com.neilturner.aerialviews.models.prefs.ImmichMediaPrefs
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import java.io.EOFException
import java.io.IOException
import java.io.InputStream
import java.util.concurrent.ConcurrentHashMap
import kotlin.math.min

@SuppressLint("UnsafeOptInUsageError")
class ImmichDataSource : BaseDataSource(true) {
    private lateinit var dataSpec: DataSpec
    private var response: Response? = null
    private var inputStream: InputStream? = null
    private var bytesRemaining: Long = C.LENGTH_UNSET.toLong()
    private var opened = false

    override fun open(dataSpec: DataSpec): Long {
        this.dataSpec = dataSpec
        val uri = dataSpec.uri
        val client = sharedClient(ImmichMediaPrefs.validateSsl)

        transferInitializing(dataSpec)

        val rangeHeader =
            if (dataSpec.length != C.LENGTH_UNSET.toLong()) {
                "bytes=${dataSpec.position}-${dataSpec.position + dataSpec.length - 1}"
            } else {
                "bytes=${dataSpec.position}-"
            }

        val request =
            Request
                .Builder()
                .url(uri.toString())
                .addHeader("Range", rangeHeader)
                .also { builder ->
                    when (ImmichMediaPrefs.authType) {
                        ImmichAuthType.API_KEY -> {
                            builder.addHeader("X-API-Key", ImmichMediaPrefs.apiKey.trim())
                        }

                        ImmichAuthType.SHARED_LINK -> {
                            // Add any necessary headers for shared link authentication
                        }

                        null -> {
                            // No authentication
                        }
                    }
                }.build()

        val openedResponse =
            try {
                client.newCall(request).execute()
            } catch (e: IOException) {
                throw IOException(e)
            }

        if (!openedResponse.isSuccessful) {
            openedResponse.close()
            throw IOException("Unexpected code ${openedResponse.code}")
        }

        val stream = openedResponse.body.byteStream()
        if (openedResponse.code == 200 && dataSpec.position > 0L) {
            try {
                skipFully(stream, dataSpec.position)
            } catch (e: IOException) {
                runCatching { stream.close() }
                runCatching { openedResponse.close() }
                throw e
            }
        }

        response = openedResponse
        inputStream = stream
        bytesRemaining = resolveBytesRemaining(openedResponse, dataSpec.position, dataSpec.length)
        opened = true
        transferStarted(dataSpec)
        return bytesRemaining
    }

    override fun read(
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

        val bytesRead =
            try {
                inputStream?.read(buffer, offset, toRead) ?: -1
            } catch (e: IOException) {
                throw IOException(e)
            }

        if (bytesRead == -1) {
            if (bytesRemaining != C.LENGTH_UNSET.toLong()) {
                throw EOFException()
            }
            return C.RESULT_END_OF_INPUT
        }

        if (bytesRemaining != C.LENGTH_UNSET.toLong()) {
            bytesRemaining -= bytesRead.toLong()
        }
        bytesTransferred(bytesRead)
        return bytesRead
    }

    override fun getUri(): Uri? = if (opened) dataSpec.uri else null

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

    private fun resolveBytesRemaining(
        openedResponse: Response,
        offset: Long,
        requestedLength: Long,
    ): Long {
        if (requestedLength != C.LENGTH_UNSET.toLong()) {
            return requestedLength
        }
        val bodyLength = openedResponse.body.contentLength()
        if (openedResponse.code == 206) {
            return if (bodyLength >= 0L) bodyLength else C.LENGTH_UNSET.toLong()
        }
        return if (bodyLength >= 0L) (bodyLength - offset).coerceAtLeast(0L) else C.LENGTH_UNSET.toLong()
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

    private companion object {
        private val clients = ConcurrentHashMap<Boolean, OkHttpClient>()

        private fun sharedClient(validateSsl: Boolean): OkHttpClient =
            clients.getOrPut(validateSsl) {
                SslHelper().createOkHttpClient(ServerConfig("", validateSsl))
            }
    }
}

class ImmichDataSourceFactory : DataSource.Factory {
    @SuppressLint("UnsafeOptInUsageError")
    override fun createDataSource(): DataSource = ImmichDataSource()
}
