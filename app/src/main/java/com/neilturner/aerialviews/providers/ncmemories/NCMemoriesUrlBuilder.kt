package com.neilturner.aerialviews.providers.ncmemories

import android.content.res.Resources
import android.net.Uri
import androidx.core.net.toUri
import com.neilturner.aerialviews.models.enums.NCMemoriesImageType
import com.neilturner.aerialviews.models.enums.NCMemoriesVideoType
import com.neilturner.aerialviews.models.prefs.NCMemoriesUrlPrefs
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrl

class NCMemoriesUrlBuilder(
    private val server: String,
    private val prefs: NCMemoriesUrlPrefs,
    private val screenWidth: Int = Resources.getSystem().displayMetrics.widthPixels,
    private val screenHeight: Int = Resources.getSystem().displayMetrics.heightPixels,
    private val uriFactory: (String) -> Uri = { it.toUri() },
) {
    fun getImageUri(
        fileId: Int,
        isVideo: Boolean,
        etag: String,
    ): Uri = uriFactory(mediaUrl(fileId, isVideo, etag).toString())

    internal fun mediaUrl(
        fileId: Int,
        isVideo: Boolean,
        etag: String,
    ): HttpUrl {
        // Authentication belongs to the transport, never to a cached media URI.
        val url =
            server
                .toHttpUrl()
                .newBuilder()
                .username("")
                .password("")
                .fragment(null)
        when {
            isVideo && prefs.videoType == NCMemoriesVideoType.TRANSCODED -> {
                url.addPathSegments("apps/memories/api/video/transcode/aerialviews/$fileId/index.m3u8")
            }

            isVideo -> {
                url.addPathSegments("apps/memories/api/stream/$fileId")
            }

            prefs.imageType == NCMemoriesImageType.ORIGINAL -> {
                url.addPathSegments("apps/memories/api/image/decodable/$fileId").setQueryParameter("etag", etag)
            }

            else -> {
                // Let the app choose fit/crop instead of asking Memories for an already cropped bitmap.
                url
                    .addPathSegments("apps/memories/api/image/preview/$fileId")
                    .setQueryParameter("x", screenWidth.toString())
                    .setQueryParameter("y", screenHeight.toString())
                    .setQueryParameter("a", "1")
            }
        }
        return url.build()
    }
}
