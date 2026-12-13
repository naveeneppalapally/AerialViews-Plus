package com.neilturner.aerialviews.youtube.core

import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.OkHttpClient
import okhttp3.Request.Builder
import okhttp3.RequestBody.Companion.toRequestBody
import org.schabi.newpipe.extractor.downloader.Downloader
import org.schabi.newpipe.extractor.downloader.Request
import org.schabi.newpipe.extractor.downloader.Response
import org.schabi.newpipe.extractor.exceptions.ReCaptchaException
import java.io.IOException
import java.util.concurrent.TimeUnit

/**
 * Application-equivalent NewPipeExtractor HTTP downloader built on OkHttp.
 */
class YouTubeOkHttpDownloader(
    private val client: OkHttpClient = defaultHttpClient(),
) : Downloader() {
    override fun execute(request: Request): Response {
        val okHttpRequest = buildOkHttpRequest(request)

        client.newCall(okHttpRequest).execute().use { response ->
            if (response.code == 429) {
                throw ReCaptchaException("YouTube rate-limited request (HTTP 429)", request.url())
            }
            return Response(
                response.code,
                response.message,
                response.headers.toMultimap(),
                if (request.httpMethod() == "HEAD") "" else readCappedBody(response),
                response.request.url.toString(),
            )
        }
    }

    private fun readCappedBody(response: okhttp3.Response): String {
        val body = response.body
        val declaredLength = body.contentLength()
        if (declaredLength > YouTubeRequestConfig.MAX_DOWNLOAD_BYTES) {
            throw IOException("NewPipe response too large ($declaredLength bytes): ${response.request.url}")
        }
        body.source().use { source ->
            source.request(YouTubeRequestConfig.MAX_DOWNLOAD_BYTES + 1)
            val buffered = source.buffer
            if (buffered.size > YouTubeRequestConfig.MAX_DOWNLOAD_BYTES) {
                throw IOException(
                    "NewPipe response exceeded ${YouTubeRequestConfig.MAX_DOWNLOAD_BYTES} bytes: ${response.request.url}",
                )
            }
            return buffered.readUtf8()
        }
    }

    private fun buildOkHttpRequest(request: Request) =
        requestBuilder(request).let { builder ->
            when (request.httpMethod()) {
                "POST" -> {
                    val mediaType = request.getHeader("Content-Type")?.toMediaTypeOrNull()
                    val body = (request.dataToSend() ?: ByteArray(0)).toRequestBody(mediaType)
                    builder.post(body).build()
                }

                "HEAD" -> {
                    builder.head().build()
                }

                else -> {
                    builder.get().build()
                }
            }
        }

    private fun requestBuilder(request: Request): Builder =
        Builder()
            .url(request.url())
            .header("User-Agent", YouTubeRequestConfig.USER_AGENT)
            .header("Referer", YouTubeRequestConfig.REFERER)
            .header("Origin", YouTubeRequestConfig.ORIGIN)
            .also { builder ->
                request.headers().forEach { (name, values) ->
                    if (name.isBlank()) {
                        return@forEach
                    }
                    builder.removeHeader(name)
                    values.forEach { value ->
                        builder.addHeader(name, value)
                    }
                }
            }

    private fun Request.getHeader(name: String): String? = headers()[name]?.firstOrNull()

    companion object {
        fun defaultHttpClient(): OkHttpClient =
            OkHttpClient
                .Builder()
                .followRedirects(true)
                .followSslRedirects(true)
                .connectTimeout(YouTubeRequestConfig.CONNECT_TIMEOUT_SECONDS, TimeUnit.SECONDS)
                .readTimeout(YouTubeRequestConfig.READ_TIMEOUT_SECONDS, TimeUnit.SECONDS)
                .writeTimeout(YouTubeRequestConfig.WRITE_TIMEOUT_SECONDS, TimeUnit.SECONDS)
                .build()
    }
}
